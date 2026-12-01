"""Decision engine: features -> model + rules -> allow / review / block, plus the
model lifecycle (labels, monitoring, retraining, shadow, canary, rollback)."""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from collections import Counter, deque
from pathlib import Path

import numpy as np

from . import drift as drift_mod
from . import explain
from .config import Settings
from .features import FEATURE_NAMES, FeatureStore, vector
from .model import TreeModel, train
from .rules import DEFAULT_RULES, Rule, validate
from .rules import evaluate as eval_rules
from .simulator import START_TS, Simulator
from .store import Store

DECISIONS = ("allow", "review", "block")


class Engine:
    def __init__(self, settings: Settings, store: Store | None = None) -> None:
        self.s = settings
        self.store = store or Store(settings.db_path)
        self.lock = threading.RLock()
        self.features = FeatureStore()
        self.sim: Simulator | None = None
        self.champion: TreeModel | None = None
        self.challenger: TreeModel | None = None
        self.challenger_stage: str | None = None  # "shadow" | "canary"
        self.challenger_pct = 0
        self.canary_routed = 0
        self.rules: list[Rule] = []
        self.references: dict[str, dict] = {}
        self.baselines: dict[str, tuple[float, int]] = {}
        self.train_metrics: dict[str, dict] = {}
        self.recent: deque = deque(maxlen=300)
        self.latencies: deque = deque(maxlen=5000)
        self.wall: deque = deque(maxlen=20000)  # (wall_ts, decision)
        self.totals: Counter = Counter()
        self.training = False
        self.training_status = ""
        self.last_retrain_wall = 0.0
        self.auto_retrain = settings.auto_retrain
        self.auto_promote = settings.auto_promote
        self.ready = False

    # ================================================================ startup
    def start(self, progress=print) -> None:
        first = self.store.scalar("SELECT COUNT(*) FROM models") == 0
        if first:
            self._bootstrap(progress)
        else:
            self._restore(progress)
        self._load_rules()
        self._load_totals()
        if first:
            self._warm_live(progress)
        self.ready = True

    def _warm_live(self, progress, n: int = 12000) -> None:
        """Fast-forward live traffic so monitoring has a baseline before anyone changes
        anything. These are ordinary scored payments; they just run at full speed."""
        progress(f"Fast-forwarding {n:,} live payments to measure the model's baseline...")
        self.step(n)
        self.wall.clear()  # keep the fast-forward burst out of the live payments-per-second chart
        self.mature_labels()
        self._baseline(self.champion.version)

    def _bootstrap(self, progress) -> None:
        progress("First start: generating simulated history and training model v1...")
        self.sim = Simulator(seed=self.s.seed, n_cards=20000)
        warm = self.s.bootstrap_txns // 2
        for _ in range(warm):  # card histories only, not used for training
            self.features.process(self.sim.next())
        rows, labels, cards = [], [], []
        for _ in range(self.s.bootstrap_txns):
            t = self.sim.next()
            rows.append(self.features.process(t))
            labels.append(int(t["is_fraud"]))
            cards.append(t["card_id"])
        X = np.array([vector(r) for r in rows], dtype=float)
        y = np.array(labels, dtype=int)
        np.savez_compressed(self._dataset_path(), X=X, y=y)
        model, metrics = train(X, y, "v1", seed=self.s.seed, threshold=self.s.review_threshold / 100, cards=cards)
        scores = [100 * model.probability(x) for x in X.tolist()]
        ref = drift_mod.build_reference(rows, scores)
        trained_on = {"bootstrap_rows": int(len(y)), "live_rows": 0, "fraud_rows": int(y.sum())}
        self._save_model(model, "champion", 100, metrics, ref, trained_on, None)
        self.champion = model
        self.references["v1"] = ref
        self.train_metrics["v1"] = metrics
        self.store.set_meta("sim_runs", "1")
        self.store.event(
            "model",
            f"Model v1 trained on {len(y):,} simulated payments (AUC {metrics['auc']:.3f}) and set live.",
            {"version": "v1", "metrics": {k: metrics[k] for k in ("auc", "precision", "recall")}},
        )
        progress(
            f"Model v1 ready: AUC {metrics['auc']:.3f}, recall {metrics['recall']:.2f}, precision {metrics['precision']:.2f}"
        )

    def _restore(self, progress) -> None:
        runs = int(self.store.get_meta("sim_runs", "1")) + 1
        self.store.set_meta("sim_runs", str(runs))
        last_ts = self.store.scalar("SELECT MAX(ts) FROM transactions") or START_TS + 2 * 86400
        self.sim = Simulator(seed=self.s.seed + runs * 101, n_cards=20000, start_ts=float(last_ts) + 1)
        rows = self.store.query(
            "SELECT card_id, ts, amount, device_id, country FROM transactions ORDER BY seq DESC LIMIT 60000"
        )
        for r in reversed(rows):
            self.features.update(r)
        for m in self.store.query("SELECT * FROM models WHERE stage IN ('champion','shadow','canary')"):
            model = TreeModel.from_dict(m["artifact"])
            self.references[m["version"]] = m["reference"]
            self.train_metrics[m["version"]] = m["metrics"]
            if m["stage"] == "champion":
                self.champion = model
            else:
                self.challenger, self.challenger_stage, self.challenger_pct = model, m["stage"], m["traffic_pct"]
        if self.champion is None:
            raise RuntimeError("No champion model in the database.")
        progress(f"Restored model {self.champion.version} and {len(rows):,} payments of card history.")

    def _dataset_path(self) -> Path:
        return self.s.data_dir / "bootstrap_dataset.npz"

    def _load_rules(self) -> None:
        rows = self.store.query("SELECT data FROM rules ORDER BY created_at")
        if not rows and self.store.get_meta("rules_seeded") is None:
            now = time.time()
            for i, r in enumerate(DEFAULT_RULES):
                rule = validate(r)
                rule.id = r["id"]
                self.store.execute(
                    "INSERT INTO rules (id, data, created_at, updated_at) VALUES (?,?,?,?)",
                    (rule.id, _json(rule.to_dict()), now + i * 1e-3, now),
                )
            self.store.set_meta("rules_seeded", "1")
            rows = self.store.query("SELECT data FROM rules ORDER BY created_at")
        self.rules = []
        for row in rows:
            d = row["data"] if isinstance(row["data"], dict) else json.loads(row["data"])
            r = validate(d)
            r.id = d["id"]
            self.rules.append(r)

    def _load_totals(self) -> None:
        for r in self.store.query(
            "SELECT decision, truth_fraud, COUNT(*) n, SUM(amount) amt FROM transactions GROUP BY decision, truth_fraud"
        ):
            key = f"{r['decision']}_{'fraud' if r['truth_fraud'] else 'genuine'}"
            self.totals[key] += r["n"]
            self.totals[key + "_amount"] += r["amt"] or 0.0

    # ================================================================ scoring
    def _decide(self, model: TreeModel, x: list[float], ctx: dict) -> dict:
        p, contrib = model.explain(x)
        model_score = int(round(100 * p))
        hits = eval_rules(self.rules, ctx)
        live = [r for r in hits if r.mode == "live"]
        points = sum(r.points for r in live if r.action == "add_points")
        score = max(0, min(100, model_score + points))
        if score >= self.s.block_threshold:
            decision = "block"
        elif score >= self.s.review_threshold:
            decision = "review"
        else:
            decision = "allow"
        actions = {r.action for r in live}
        if "block" in actions:
            decision = "block"
        elif "allow" in actions:
            decision = "allow"
        elif "review" in actions and decision == "allow":
            decision = "review"
        return {
            "p": p,
            "contrib": contrib,
            "model_score": model_score,
            "score": score,
            "decision": decision,
            "hits": hits,
        }

    def _route_to_challenger(self, txn_id: str) -> bool:
        if self.challenger is None or self.challenger_stage != "canary":
            return False
        bucket = int(hashlib.sha256(txn_id.encode()).hexdigest()[:8], 16) % 100
        return bucket < self.challenger_pct

    def process(self, txn: dict) -> dict:
        """Score one payment. Returns the stored decision record."""
        with self.lock:
            t0 = time.perf_counter()
            feats = self.features.compute(txn)
            x = vector(feats)
            ctx = {**txn, **feats}
            ctx.pop("is_fraud", None)
            ctx.pop("pattern", None)
            use_challenger = self._route_to_challenger(txn["txn_id"])
            primary = self.challenger if use_challenger else self.champion
            main = self._decide(primary, x, ctx)
            other_model = self.champion if use_challenger else self.challenger
            other = self._decide(other_model, x, ctx) if other_model is not None else None
            latency = (time.perf_counter() - t0) * 1000
            self.features.update(txn)
            if use_challenger:
                self.canary_routed += 1

            reasons = explain.reasons(main["contrib"], feats)
            for r in main["hits"]:
                reasons.append(
                    {
                        "kind": "rule",
                        "rule_id": r.id,
                        "label": r.name,
                        "mode": r.mode,
                        "action": r.action,
                        "points": r.points,
                    }
                )
            row = {
                **{
                    k: txn[k]
                    for k in (
                        "txn_id",
                        "ts",
                        "card_id",
                        "amount",
                        "currency",
                        "merchant_category",
                        "merchant_id",
                        "country",
                        "device_id",
                        "channel",
                    )
                },
                "truth_fraud": bool(txn.get("is_fraud", False)),
                "pattern": txn.get("pattern", "unknown"),
                "features": {k: round(v, 4) for k, v in feats.items()},
                "score": main["score"],
                "model_score": main["model_score"],
                "decision": main["decision"],
                "model_version": primary.version,
                "route": "canary" if use_challenger else "champion",
                "reasons": reasons,
                "rule_hits": [{"id": r.id, "mode": r.mode} for r in main["hits"]],
                "shadow_version": other_model.version if other else None,
                "shadow_score": other["score"] if other else None,
                "shadow_decision": other["decision"] if other else None,
                "latency_ms": round(latency, 3),
                "processed_at": time.time(),
            }
            self.store.add_txn(row)
            self.latencies.append(latency)
            self.wall.append((row["processed_at"], row["decision"]))
            key = f"{row['decision']}_{'fraud' if row['truth_fraud'] else 'genuine'}"
            self.totals[key] += 1
            self.totals[key + "_amount"] += row["amount"]
            self.recent.append(
                {
                    k: row[k]
                    for k in (
                        "txn_id",
                        "ts",
                        "card_id",
                        "amount",
                        "merchant_category",
                        "country",
                        "channel",
                        "score",
                        "decision",
                        "model_version",
                        "route",
                        "truth_fraud",
                        "pattern",
                        "latency_ms",
                    )
                }
                | {"top_reason": reasons[0]["label"] if reasons else "", "processed_at": row["processed_at"]}
            )
            return row

    def score_only(self, txn: dict) -> dict:
        """Score a payment from the public API without changing any card history."""
        with self.lock:
            t0 = time.perf_counter()
            feats = self.features.compute(txn)
            ctx = {**txn, **feats}
            res = self._decide(self.champion, vector(feats), ctx)
            latency = (time.perf_counter() - t0) * 1000
        return {
            "decision": res["decision"],
            "score": res["score"],
            "model_score": res["model_score"],
            "model_version": self.champion.version,
            "reasons": explain.reasons(res["contrib"], feats)
            + [
                {
                    "kind": "rule",
                    "rule_id": r.id,
                    "label": r.name,
                    "mode": r.mode,
                    "action": r.action,
                    "points": r.points,
                }
                for r in res["hits"]
            ],
            "features": {k: round(v, 4) for k, v in feats.items()},
            "latency_ms": round(latency, 3),
        }

    def step(self, n: int) -> None:
        for _ in range(n):
            with self.lock:
                txn = self.sim.next()
            self.process(txn)

    # ================================================================= labels
    def mature_labels(self) -> int:
        """Outcomes arrive later in real life (chargebacks, customer disputes).

        After ``label_delay_s`` simulated seconds, every payment that is not waiting
        for an analyst gets its true outcome. Review-queue items wait for a person;
        those nobody handles within three times that delay are resolved by the
        simulated analyst team, so held payments are not left out of the metrics
        (leaving them out would hide exactly the fraud the system caught).
        """
        self.store.flush()
        now = time.time()
        cutoff = self.sim.clock - self.s.label_delay_s
        n = self.store.execute(
            "UPDATE transactions SET label=truth_fraud, "
            "label_source=CASE WHEN truth_fraud=1 THEN 'chargeback' ELSE 'no_dispute' END, labeled_at=? "
            "WHERE label IS NULL AND decision!='review' AND ts<?",
            (now, cutoff),
        )
        n += self.store.execute(
            "UPDATE transactions SET label=truth_fraud, label_source='simulated_analyst', labeled_at=? "
            "WHERE label IS NULL AND decision='review' AND ts<?",
            (now, self.sim.clock - 3 * self.s.label_delay_s),
        )
        return n

    def review(self, txn_id: str, label: str, note: str | None = None) -> bool:
        if label not in ("fraud", "genuine"):
            raise ValueError("label must be 'fraud' or 'genuine'")
        return self.store.set_label(txn_id, 1 if label == "fraud" else 0, "analyst", (note or "")[:500] or None)

    def auto_review(self, limit: int = 200) -> int:
        """Demo helper: a simulated analyst resolves pending reviews using the ground truth."""
        self.store.flush()
        rows = self.store.query(
            "SELECT txn_id, truth_fraud FROM transactions WHERE decision='review' AND label IS NULL ORDER BY seq LIMIT ?",
            (limit,),
        )
        for r in rows:
            self.store.set_label(r["txn_id"], r["truth_fraud"], "simulated_analyst")
        if rows:
            self.store.event("review", f"Simulated analyst resolved {len(rows)} review(s).")
        return len(rows)

    # ============================================================= monitoring
    def performance(self, version: str, window: int | None = None, shadow: bool = False) -> dict:
        """Live performance of one model on payments that already have an outcome.

        For the deciding model this uses the model's own score (before rules), so it is
        comparable with the metrics measured at training time.
        """
        window = window or self.s.drift_window
        col_s, col_v = ("shadow_score", "shadow_version") if shadow else ("model_score", "model_version")
        rows = self.store.query(
            f"SELECT {col_s} AS s, label, amount, card_id FROM transactions WHERE {col_v}=? AND label IS NOT NULL "
            f"ORDER BY seq DESC LIMIT ?",
            (version, window),
        )
        return _perf(
            [r["s"] for r in rows],
            [r["label"] for r in rows],
            self.s.review_threshold,
            [r["amount"] for r in rows],
            [r["card_id"] for r in rows],
        )

    def _baseline(self, version: str) -> tuple[float, int] | None:
        """How well a model did on its first large window of live outcomes: (card_recall, fraud cards).

        Comparing live with live avoids false alarms from offline/online measurement
        differences; comparing with the offline test set would mix the two.
        """
        if version in self.baselines:
            return self.baselines[version]
        stored = self.store.get_meta(f"baseline_{version}")
        if stored is not None:
            p, n = stored.split(",")
            self.baselines[version] = (float(p), int(n))
            return self.baselines[version]
        perf = self.performance(version, window=self.s.drift_window * 2)
        if perf["fraud_cards"] < 80:
            return None
        self.baselines[version] = (perf["card_recall"], perf["fraud_cards"])
        self.store.set_meta(f"baseline_{version}", f"{perf['card_recall']},{perf['fraud_cards']}")
        self.store.event(
            "model",
            f"Live baseline for {version}: catches {perf['card_recall']:.0%} of fraud attacks "
            f"({perf['fraud_cards']} compromised cards). Drift is measured against this.",
        )
        return self.baselines[version]

    def monitoring(self) -> dict:
        self.store.flush()
        champ = self.champion.version
        rows = self.store.query(
            "SELECT features, model_score FROM transactions WHERE model_version=? ORDER BY seq DESC LIMIT ?",
            (champ, self.s.drift_window),
        )
        ref = self.references.get(champ)
        if ref is None:
            m = self.store.one("SELECT reference FROM models WHERE version=?", (champ,))
            ref = self.references[champ] = m["reference"]
        if len(rows) < 200:
            return {"status": "warming_up", "rows": len(rows), "model": champ}
        cmp = drift_mod.compare(ref, [r["features"] for r in rows], [r["model_score"] for r in rows])
        feats = cmp["features"]
        worst = max(feats.items(), key=lambda kv: kv[1]["psi"])
        perf = self.performance(champ)
        # Baseline = how well this model did on its first window of live outcomes.
        # Comparing live with live avoids false alarms from offline/online measurement
        # differences; comparing with the test set would mix the two.
        base = self._baseline(champ)
        recall_drop = z = None
        if base is not None and perf["fraud_cards"] >= 30:
            p0, n0 = base
            p1, n1 = perf["card_recall"], perf["fraud_cards"]
            recall_drop = round(p0 - p1, 4)
            # Two-proportion z-test, so normal sampling noise does not raise alarms.
            pooled = (p0 * n0 + p1 * n1) / (n0 + n1)
            se = (pooled * (1 - pooled) * (1 / n0 + 1 / n1)) ** 0.5
            z = round((p0 - p1) / se, 2) if se > 0 else 0.0
        st = drift_mod.status(worst[1]["psi"], self.s.psi_warn, self.s.psi_alert)
        if recall_drop is not None and recall_drop >= self.s.recall_drop_alert and z >= 3:
            st = "drift"
        return {
            "status": st,
            "model": champ,
            "rows": len(rows),
            "worst_feature": worst[0],
            "worst_psi": worst[1]["psi"],
            "features": feats,
            "score": cmp.get("score"),
            "performance": perf,
            "train_recall": base[0] if base else None,
            "baseline_cards": base[1] if base else None,
            "recall_drop": recall_drop,
            "z": z,
            "thresholds": {"warn": self.s.psi_warn, "alert": self.s.psi_alert, "recall_drop": self.s.recall_drop_alert},
        }

    def performance_timeline(self, version: str | None = None, buckets: int = 20, size: int = 500) -> list[dict]:
        """Recall / false-positive rate over consecutive blocks of labeled payments."""
        self.store.flush()
        params: list = []
        where = "label IS NOT NULL"
        if version:
            where += " AND model_version=?"
            params.append(version)
        rows = self.store.query(
            f"SELECT model_score, label, amount, card_id, model_version FROM transactions WHERE {where} "
            f"ORDER BY seq DESC LIMIT ?",
            params + [buckets * size],
        )
        rows.reverse()
        out = []
        for i in range(0, len(rows), size):
            chunk = rows[i : i + size]
            if len(chunk) < size // 2:
                continue
            p = _perf(
                [r["model_score"] for r in chunk],
                [r["label"] for r in chunk],
                self.s.review_threshold,
                [r["amount"] for r in chunk],
                [r["card_id"] for r in chunk],
            )
            p["model"] = Counter(r["model_version"] for r in chunk).most_common(1)[0][0]
            out.append(p)
        return out

    # ============================================================== lifecycle
    def retrain(self, reason: str = "manual") -> str:
        """Train a challenger in the background. Returns its version id."""
        with self.lock:
            if self.training:
                raise RuntimeError("A model is already training.")
            if self.challenger is not None:
                raise RuntimeError(
                    f"Model {self.challenger.version} is still being evaluated. Promote or reject it first."
                )
            labeled = self.store.scalar("SELECT COUNT(*) FROM transactions WHERE label IS NOT NULL") or 0
            if labeled < self.s.min_labels_for_retrain:
                raise RuntimeError(
                    f"Need at least {self.s.min_labels_for_retrain:,} labeled payments to retrain (have {labeled:,})."
                )
            n = (self.store.scalar("SELECT COUNT(*) FROM models") or 0) + 1
            version = f"v{n}"
            self.training = True
            self.training_status = f"Training {version}..."
        threading.Thread(target=self._train_challenger, args=(version, reason), daemon=True, name="trainer").start()
        return version

    def _train_challenger(self, version: str, reason: str) -> None:
        try:
            self.store.flush()
            live = self.store.query(
                "SELECT features, label, card_id FROM transactions WHERE label IS NOT NULL ORDER BY seq DESC LIMIT 60000"
            )
            live.reverse()
            Xl = np.array([vector(r["features"]) for r in live], dtype=float)
            yl = np.array([r["label"] for r in live], dtype=int)
            boot_X = np.zeros((0, len(FEATURE_NAMES)))
            boot_y = np.zeros(0, dtype=int)
            if self._dataset_path().exists():
                d = np.load(self._dataset_path())
                keep = min(len(d["y"]), 30000)
                boot_X, boot_y = d["X"][-keep:], d["y"][-keep:]
            # Older bootstrap data first, live outcomes last: the hold-out set is the most recent live traffic.
            X = np.vstack([boot_X, Xl])
            y = np.concatenate([boot_y, yl])
            # Recent live outcomes count three times as much as the old bootstrap history,
            # so a new fraud pattern is learned from relatively few examples.
            w = np.concatenate([np.ones(len(boot_y)), np.full(len(yl), 3.0)])
            model, metrics = train(
                X,
                y,
                version,
                seed=self.s.seed + len(y),
                threshold=self.s.review_threshold / 100,
                weights=w,
                refit=True,
                cards=[f"boot_{i}" for i in range(len(boot_y))] + [r["card_id"] for r in live],
            )
            ref_rows = [r["features"] for r in live[-20000:]]
            scores = [100 * model.probability(vector(f)) for f in ref_rows]
            ref = drift_mod.build_reference(ref_rows, scores)
            trained_on = {
                "bootstrap_rows": int(len(boot_y)),
                "live_rows": int(len(yl)),
                "fraud_rows": int(y.sum()),
                "reason": reason,
            }
            with self.lock:
                parent = self.champion.version
                self._save_model(model, "shadow", 0, metrics, ref, trained_on, parent)
                self.challenger, self.challenger_stage, self.challenger_pct = model, "shadow", 0
                self.references[version] = ref
                self.train_metrics[version] = metrics
                self.canary_routed = 0
                self.last_retrain_wall = time.time()
                self.training_status = ""
            self.store.event(
                "model",
                f"Model {version} trained ({reason}) on {len(y):,} payments, AUC {metrics['auc']:.3f}. "
                f"Running in shadow mode next to {parent}: it scores every payment but decides nothing.",
                {"version": version, "metrics": {k: metrics[k] for k in ("auc", "precision", "recall")}},
            )
        except Exception as e:  # keep the platform running if training fails
            self.training_status = f"Training {version} failed: {e}"
            self.store.event("error", f"Training {version} failed: {e}")
        finally:
            self.training = False

    def set_stage(self, version: str, stage: str, pct: int = 0, reason: str = "manual") -> None:
        with self.lock:
            if self.challenger is None or self.challenger.version != version:
                raise RuntimeError(f"{version} is not the model under evaluation.")
            if stage == "shadow":
                self.challenger_stage, self.challenger_pct = "shadow", 0
                self.store.execute("UPDATE models SET stage='shadow', traffic_pct=0 WHERE version=?", (version,))
                self.store.event("model", f"{version} back in shadow mode ({reason}).")
            elif stage == "canary":
                pct = int(max(1, min(99, pct)))
                self.challenger_stage, self.challenger_pct = "canary", pct
                self.canary_routed = 0
                self.store.execute("UPDATE models SET stage='canary', traffic_pct=? WHERE version=?", (pct, version))
                self.store.event("model", f"{version} now decides {pct}% of payments (canary, {reason}).")
            elif stage == "champion":
                old = self.champion.version
                self._snapshot_live_metrics(old)
                self.store.execute("UPDATE models SET stage='retired', traffic_pct=0 WHERE version=?", (old,))
                self.store.execute("UPDATE models SET stage='champion', traffic_pct=100 WHERE version=?", (version,))
                self.champion = self.challenger
                self.challenger, self.challenger_stage, self.challenger_pct = None, None, 0
                self.store.event(
                    "model", f"{version} promoted to champion ({reason}). {old} retired, kept for rollback."
                )
            elif stage == "retired":
                self._snapshot_live_metrics(version, shadow=True)
                self.store.execute("UPDATE models SET stage='retired', traffic_pct=0 WHERE version=?", (version,))
                self.challenger, self.challenger_stage, self.challenger_pct = None, None, 0
                self.store.event("model", f"{version} rejected ({reason}). {self.champion.version} stays live.")
            else:
                raise ValueError(f"Unknown stage {stage!r}")

    def rollback(self) -> str:
        with self.lock:
            current = self.champion.version
            row = self.store.one("SELECT parent FROM models WHERE version=?", (current,))
            parent = row and row["parent"]
            if not parent:
                raise RuntimeError(f"{current} has no previous model to roll back to.")
            m = self.store.one("SELECT * FROM models WHERE version=?", (parent,))
            if self.challenger is not None:
                self.set_stage(self.challenger.version, "retired", reason="rollback")
            self._snapshot_live_metrics(current)
            self.store.execute("UPDATE models SET stage='retired', traffic_pct=0 WHERE version=?", (current,))
            self.store.execute("UPDATE models SET stage='champion', traffic_pct=100 WHERE version=?", (parent,))
            self.champion = TreeModel.from_dict(m["artifact"])
            self.references[parent] = m["reference"]
            self.train_metrics[parent] = m["metrics"]
            self.store.event("model", f"Rolled back from {current} to {parent}.")
            return parent

    def _snapshot_live_metrics(self, version: str, shadow: bool = False) -> None:
        perf = self.performance(version, shadow=shadow)
        self.store.execute("UPDATE models SET live_metrics=? WHERE version=?", (_json(perf), version))

    def compare_challenger(self) -> dict | None:
        """Champion vs challenger on the same labeled payments (shadow comparison)."""
        if self.challenger is None:
            return None
        self.store.flush()
        cv = self.challenger.version
        rows = self.store.query(
            "SELECT score, shadow_score, model_version, label, amount, card_id FROM transactions "
            "WHERE label IS NOT NULL AND (shadow_version=? OR model_version=?) ORDER BY seq DESC LIMIT 20000",
            (cv, cv),
        )
        champ_s, chal_s, labels, amounts, cards = [], [], [], [], []
        for r in rows:
            if r["model_version"] == cv:  # canary-routed: the champion was the shadow
                chal_s.append(r["score"])
                champ_s.append(r["shadow_score"])
            else:
                champ_s.append(r["score"])
                chal_s.append(r["shadow_score"])
            labels.append(r["label"])
            amounts.append(r["amount"])
            cards.append(r["card_id"])
        champ = _perf(champ_s, labels, self.s.review_threshold, amounts, cards)
        chal = _perf(chal_s, labels, self.s.review_threshold, amounts, cards)
        verdict, why = _gate(champ, chal, self.s.shadow_min_labeled)
        return {
            "champion": self.champion.version,
            "challenger": cv,
            "stage": self.challenger_stage,
            "traffic_pct": self.challenger_pct,
            "labeled": len(labels),
            "needed": self.s.shadow_min_labeled,
            "champion_perf": champ,
            "challenger_perf": chal,
            "verdict": verdict,
            "why": why,
            "canary_routed": self.canary_routed,
        }

    def lifecycle_tick(self) -> None:
        """Called every few seconds by the runner: auto-retrain and auto-promote."""
        if self.challenger is None and not self.training and self.auto_retrain:
            if time.time() - self.last_retrain_wall > 60:
                mon = self.monitoring()
                if mon.get("status") == "drift":
                    try:
                        v = self.retrain(reason=f"drift detected ({drift_label(mon)})")
                        self.store.event("drift", f"Drift detected: {drift_label(mon)}. Retraining {v} automatically.")
                    except RuntimeError:
                        self.last_retrain_wall = time.time()  # not enough labels yet; try again later
            return
        if self.challenger is None or not self.auto_promote:
            return
        cmp = self.compare_challenger()
        if cmp is None:
            return
        if self.challenger_stage == "shadow":
            if cmp["verdict"] == "promote":
                self.set_stage(
                    cmp["challenger"], "canary", self.s.canary_steps[0], reason="passed shadow test: " + cmp["why"]
                )
            elif cmp["verdict"] == "reject":
                self.set_stage(cmp["challenger"], "retired", reason=cmp["why"])
        elif self.challenger_stage == "canary":
            if cmp["verdict"] == "reject":
                self.set_stage(cmp["challenger"], "retired", reason="canary guardrail: " + cmp["why"])
                return
            if self.canary_routed >= self.s.canary_step_txns * max(1, self.challenger_pct // 10):
                steps = [s for s in self.s.canary_steps if s > self.challenger_pct]
                if not steps or steps[0] >= 100:
                    self.set_stage(cmp["challenger"], "champion", reason="canary rollout completed")
                else:
                    self.set_stage(cmp["challenger"], "canary", steps[0], reason="canary step healthy")

    # ================================================================ helpers
    def _save_model(self, model, stage, pct, metrics, ref, trained_on, parent) -> None:
        self.store.execute(
            "INSERT INTO models (version, created_at, stage, traffic_pct, metrics, artifact, reference, trained_on, parent) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                model.version,
                time.time(),
                stage,
                pct,
                _json(metrics),
                _json(model.to_dict()),
                _json(ref),
                _json(trained_on),
                parent,
            ),
        )

    def stats(self) -> dict:
        now = time.time()
        recent = [(t, d) for t, d in list(self.wall) if now - t <= 10]
        lat = sorted(self.latencies)
        t = self.totals
        total = sum(t[f"{d}_{k}"] for d in DECISIONS for k in ("fraud", "genuine"))
        fraud_total = sum(t[f"{d}_fraud"] for d in DECISIONS)
        timeline = Counter()
        for ts, d in list(self.wall):
            if now - ts <= 120:
                timeline[(int(now - ts), d)] += 1
        series = [{d: timeline[(i, d)] for d in DECISIONS} | {"ago": i} for i in range(119, -1, -1)]
        pending = self.store.scalar("SELECT COUNT(*) FROM transactions WHERE decision='review' AND label IS NULL") or 0
        return {
            "tps": round(len(recent) / 10, 1),
            "total": total,
            "decisions": {d: t[f"{d}_fraud"] + t[f"{d}_genuine"] for d in DECISIONS},
            "fraud_total": fraud_total,
            "fraud_caught": t["block_fraud"] + t["review_fraud"],
            "fraud_missed": t["allow_fraud"],
            "false_blocks": t["block_genuine"],
            "false_reviews": t["review_genuine"],
            "money_saved": round(t["block_fraud_amount"] + t["review_fraud_amount"], 2),
            "money_lost": round(t["allow_fraud_amount"], 2),
            "genuine_blocked_amount": round(t["block_genuine_amount"], 2),
            "latency": {
                "p50": _pct(lat, 0.5),
                "p95": _pct(lat, 0.95),
                "p99": _pct(lat, 0.99),
                "max": round(lat[-1], 3) if lat else None,
            },
            "pending_reviews": pending,
            "series": series,
            "champion": self.champion.version if self.champion else None,
            "challenger": self.challenger.version if self.challenger else None,
            "challenger_stage": self.challenger_stage,
            "challenger_pct": self.challenger_pct,
            "training": self.training,
            "training_status": self.training_status,
            "sim_clock": self.sim.clock if self.sim else None,
        }


def drift_label(mon: dict) -> str:
    if mon.get("recall_drop") is not None and mon["recall_drop"] >= mon["thresholds"]["recall_drop"]:
        return f"share of fraud attacks caught fell {mon['recall_drop'] * 100:.0f} points"
    return f"{mon.get('worst_feature')} PSI {mon.get('worst_psi', 0):.2f}"


def _perf(scores: list, labels: list, threshold: int, amounts: list | None = None, cards: list | None = None) -> dict:
    """Confusion counts at the review threshold.

    * ``recall``: share of fraud payments flagged.
    * ``card_recall``: share of compromised cards where at least one fraud payment was
      flagged. A card-testing burst of 10 payments counts once, so this tracks how
      many fraud *attacks* are noticed. It is the signal used for drift and promotion.
    * ``amount_recall``: share of fraud money flagged.
    """
    tp = fp = fn = tn = 0
    caught_amt = fraud_amt = 0.0
    fraud_cards: set = set()
    caught_cards: set = set()
    amounts = amounts if amounts is not None else [0.0] * len(labels)
    cards = cards if cards is not None else list(range(len(labels)))
    for s, y, a, c in zip(scores, labels, amounts, cards, strict=False):
        if s is None:
            continue
        flagged = s >= threshold
        if y:
            tp += flagged
            fn += not flagged
            fraud_amt += a
            fraud_cards.add(c)
            if flagged:
                caught_amt += a
                caught_cards.add(c)
        else:
            fp += flagged
            tn += not flagged
    frauds = tp + fn
    genuine = fp + tn
    return {
        "rows": frauds + genuine,
        "frauds": frauds,
        "fraud_cards": len(fraud_cards),
        "card_recall": round(len(caught_cards) / len(fraud_cards), 4) if fraud_cards else 0.0,
        "amount_recall": round(caught_amt / fraud_amt, 4) if fraud_amt else 0.0,
        "fraud_amount": round(fraud_amt, 2),
        "missed_amount": round(fraud_amt - caught_amt, 2),
        "recall": round(tp / frauds, 4) if frauds else 0.0,
        "precision": round(tp / (tp + fp), 4) if tp + fp else 0.0,
        "fpr": round(fp / genuine, 5) if genuine else 0.0,
        "caught": tp,
        "missed": fn,
        "false_alarms": fp,
    }


def _gate(champ: dict, chal: dict, min_rows: int) -> tuple[str, str]:
    if chal["rows"] < min_rows or chal["frauds"] < 20:
        return "wait", f"collecting outcomes ({chal['rows']}/{min_rows} labeled, {chal['frauds']}/20 frauds)"
    card_gain = chal["card_recall"] - champ["card_recall"]
    count_gain = chal["recall"] - champ["recall"]
    fpr_change = chal["fpr"] - champ["fpr"]
    if card_gain < -0.01 or count_gain < -0.02:
        return "reject", (
            f"catches less fraud (attacks {chal['card_recall']:.0%} vs {champ['card_recall']:.0%}, "
            f"payments {chal['recall']:.0%} vs {champ['recall']:.0%})"
        )
    if fpr_change > 0.003:
        return "reject", f"too many false alarms ({chal['fpr']:.2%} vs {champ['fpr']:.2%})"
    if card_gain >= 0.02 or fpr_change <= -0.002:
        return "promote", (
            f"fraud attacks caught {champ['card_recall']:.0%} -> {chal['card_recall']:.0%}, "
            f"false alarms {champ['fpr']:.2%} -> {chal['fpr']:.2%}"
        )
    return "reject", "no meaningful improvement over the live model"


def _pct(sorted_vals: list[float], q: float):
    if not sorted_vals:
        return None
    return round(sorted_vals[min(len(sorted_vals) - 1, int(q * len(sorted_vals)))], 3)


def _json(v) -> str:
    return json.dumps(v, separators=(",", ":"))


def new_rule_id() -> str:
    return "r_" + uuid.uuid4().hex[:8]
