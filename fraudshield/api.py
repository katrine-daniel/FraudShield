"""HTTP API and dashboard server."""

from __future__ import annotations

import hmac
import json
import threading
import time
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, explain
from .config import ROOT, Settings, load_settings
from .engine import Engine, new_rule_id
from .features import FEATURE_LABELS
from .model import TreeModel
from .rules import ALLOWED_FIELDS, OPS, RuleError, validate
from .rules import evaluate as eval_rules
from .runner import Runner
from .simulator import CATEGORIES, PATTERNS

WEB = ROOT / "web"


class SimControl(BaseModel):
    running: bool | None = None
    rate: float | None = Field(default=None, ge=1, le=500)
    attack: bool | None = None
    new_pattern: bool | None = None


class ReviewIn(BaseModel):
    label: Literal["fraud", "genuine"]
    note: str | None = Field(default=None, max_length=500)


class StageIn(BaseModel):
    stage: Literal["shadow", "canary", "champion", "retired"]
    traffic_pct: int = Field(default=10, ge=1, le=99)


class AutoIn(BaseModel):
    auto_retrain: bool | None = None
    auto_promote: bool | None = None


class ScoreIn(BaseModel):
    card_id: str = Field(min_length=1, max_length=40)
    amount: float = Field(ge=0, le=1_000_000)
    merchant_category: Literal[CATEGORIES] = "grocery"  # type: ignore[valid-type]
    country: str = Field(default="IN", min_length=2, max_length=2)
    device_id: str = Field(default="dev_unknown", min_length=1, max_length=40)
    channel: Literal["app", "web", "pos"] = "web"
    merchant_id: str = Field(default="m_api", max_length=40)
    ts: float | None = None


class State:
    engine: Engine
    runner: Runner
    boot_error: str = ""
    boot_log: list[str]


def create_app(settings: Settings | None = None, start_runner: bool = True) -> FastAPI:
    settings = settings or load_settings()
    state = State()
    state.boot_log = []
    state.engine = Engine(settings)
    state.runner = Runner(state.engine, rate=settings.sim_rate, autostart=settings.sim_autostart)

    def boot() -> None:
        try:
            state.engine.start(progress=state.boot_log.append)
            if start_runner:
                state.runner.start()
        except Exception as e:  # surfaced on /health and in the UI
            state.boot_error = f"{type(e).__name__}: {e}"

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        t = threading.Thread(target=boot, daemon=True, name="boot")
        t.start()
        if not start_runner:  # tests: wait for the engine synchronously
            t.join()
        yield
        if start_runner:
            state.runner.stop()
        state.engine.store.close()

    app = FastAPI(title="FraudShield", version=__version__, lifespan=lifespan)
    app.state.fs = state

    # ------------------------------------------------------------------ guards
    def engine() -> Engine:
        if state.boot_error:
            raise HTTPException(500, f"Startup failed: {state.boot_error}")
        if not state.engine.ready:
            raise HTTPException(503, "Starting up: training the first model.")
        return state.engine

    def write_access(request: Request) -> None:
        if settings.api_token:
            header = request.headers.get("authorization", "")
            supplied = header[7:] if header.lower().startswith("bearer ") else ""
            if not hmac.compare_digest(supplied, settings.api_token):
                raise HTTPException(401, "A valid API token is required for changes.")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        # Scripts only from this server; inline style attributes are allowed for chart sizing.
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        response.headers["Server-Timing"] = f"app;dur={(time.perf_counter() - started) * 1000:.1f}"
        return response

    # ------------------------------------------------------------------ health
    @app.get("/health")
    def health():
        e = state.engine
        return {
            "status": "error" if state.boot_error else ("ok" if e.ready else "starting"),
            "error": state.boot_error or None,
            "log": state.boot_log[-5:],
            "version": __version__,
            "simulator_running": state.runner.running,
            "loop_errors": state.runner.errors,
        }

    # ------------------------------------------------------------------- stats
    @app.get("/api/stats")
    def stats(e: Engine = Depends(engine)):
        out = e.stats()
        out["simulator"] = sim_state(e)
        return out

    def sim_state(e: Engine) -> dict:
        return {
            "running": state.runner.running,
            "rate": state.runner.rate,
            "attack": e.sim.attack_active,
            "new_pattern": e.sim.new_pattern,
            "auto_retrain": e.auto_retrain,
            "auto_promote": e.auto_promote,
            "token_required": bool(settings.api_token),
        }

    @app.get("/api/feed")
    def feed(after: float = 0.0, limit: int = Query(60, ge=1, le=300), e: Engine = Depends(engine)):
        items = [r for r in list(e.recent) if r["processed_at"] > after]
        return {"items": items[-limit:]}

    # ------------------------------------------------------------ transactions
    @app.get("/api/transactions")
    def transactions(
        decision: str | None = None,
        label: Literal["fraud", "genuine", "pending", "none"] | None = None,
        truth: Literal["fraud", "genuine"] | None = None,
        category: str | None = None,
        country: str | None = None,
        min_score: int | None = Query(None, ge=0, le=100),
        max_score: int | None = Query(None, ge=0, le=100),
        model: str | None = None,
        q: str | None = Query(None, max_length=60),
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0, le=100000),
        e: Engine = Depends(engine),
    ):
        e.store.flush()
        where, params = ["1=1"], []
        if decision in ("allow", "review", "block"):
            where.append("decision=?")
            params.append(decision)
        if label == "fraud":
            where.append("label=1")
        elif label == "genuine":
            where.append("label=0")
        elif label == "pending":
            where.append("label IS NULL AND decision='review'")
        elif label == "none":
            where.append("label IS NULL")
        if truth:
            where.append("truth_fraud=?")
            params.append(1 if truth == "fraud" else 0)
        if category:
            where.append("merchant_category=?")
            params.append(category)
        if country:
            where.append("country=?")
            params.append(country.upper())
        if min_score is not None:
            where.append("score>=?")
            params.append(min_score)
        if max_score is not None:
            where.append("score<=?")
            params.append(max_score)
        if model:
            where.append("model_version=?")
            params.append(model)
        if q:
            where.append("(txn_id=? OR card_id=? OR device_id=?)")
            params += [q.strip()] * 3
        cols = (
            "seq, txn_id, ts, card_id, amount, merchant_category, country, channel, score, decision, "
            "model_version, route, truth_fraud, pattern, label, label_source, latency_ms, reasons"
        )
        sql_where = " AND ".join(where)
        rows = e.store.query(
            f"SELECT {cols} FROM transactions WHERE {sql_where} ORDER BY seq DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
        )
        for r in rows:
            reasons = r.pop("reasons") or []
            r["top_reason"] = reasons[0]["label"] if reasons else ""
        total = e.store.scalar(
            f"SELECT COUNT(*) FROM (SELECT 1 FROM transactions WHERE {sql_where} LIMIT 10001)", params
        )
        return {"items": rows, "total": total, "limit": limit, "offset": offset}

    model_cache: dict[str, TreeModel] = {}

    def model_by_version(e: Engine, v: str) -> TreeModel | None:
        for m in (e.champion, e.challenger):
            if m is not None and m.version == v:
                return m
        if v not in model_cache:
            row = e.store.one("SELECT artifact FROM models WHERE version=?", (v,))
            if row is None:
                return None
            model_cache[v] = TreeModel.from_dict(row["artifact"])
        return model_cache[v]

    @app.get("/api/transactions/{txn_id}")
    def transaction(txn_id: str, e: Engine = Depends(engine)):
        e.store.flush()
        row = e.store.one("SELECT * FROM transactions WHERE txn_id=?", (txn_id,))
        if row is None:
            raise HTTPException(404, "Payment not found.")
        m = model_by_version(e, row["model_version"])
        if m is not None:
            from .features import vector

            p, contrib = m.explain(vector(row["features"]))
            row["model_probability"] = round(p, 5)
            # Every feature's exact contribution (log_amount folded into amount), so they add up.
            if "log_amount" in contrib:
                contrib = dict(contrib)
                contrib["amount"] = contrib.get("amount", 0.0) + contrib.pop("log_amount")
            row["contributions"] = sorted(
                (
                    {
                        "feature": k,
                        "label": FEATURE_LABELS.get(k, k),
                        "value": explain.describe_value(k, row["features"].get(k, 0)),
                        "impact": round(v, 4),
                    }
                    for k, v in contrib.items()
                ),
                key=lambda d: -abs(d["impact"]),
            )[:12]
            row["base_logodds"] = round(m.base, 4)
            row["lowering"] = explain.lowering(contrib, row["features"])
        row["card_history"] = e.store.query(
            "SELECT txn_id, ts, amount, merchant_category, country, device_id, channel, score, decision "
            "FROM transactions WHERE card_id=? AND seq<? ORDER BY seq DESC LIMIT 8",
            (row["card_id"], row["seq"]),
        )
        row["pattern_description"] = PATTERNS.get(row["pattern"], "Normal customer behaviour")
        return row

    # ----------------------------------------------------------------- reviews
    @app.get("/api/reviews")
    def reviews(limit: int = Query(50, ge=1, le=200), e: Engine = Depends(engine)):
        e.store.flush()
        rows = e.store.query(
            "SELECT txn_id, ts, card_id, amount, merchant_category, country, channel, score, model_version, reasons "
            "FROM transactions WHERE decision='review' AND label IS NULL ORDER BY score DESC, seq LIMIT ?",
            (limit,),
        )
        done = e.store.query(
            "SELECT txn_id, amount, score, label, label_source, labeled_at, truth_fraud FROM transactions "
            "WHERE decision='review' AND label IS NOT NULL ORDER BY labeled_at DESC LIMIT 15"
        )
        agg = e.store.one(
            "SELECT COUNT(*) n, SUM(label=1) fraud, SUM(label=0) genuine, SUM(label_source='analyst') by_analyst "
            "FROM transactions WHERE decision='review' AND label IS NOT NULL"
        )
        pending = e.store.scalar("SELECT COUNT(*) FROM transactions WHERE decision='review' AND label IS NULL")
        return {"items": rows, "recent": done, "summary": agg, "pending": pending}

    @app.post("/api/reviews/auto", dependencies=[Depends(write_access)])
    def auto_review(e: Engine = Depends(engine)):
        return {"resolved": e.auto_review()}

    @app.post("/api/reviews/{txn_id}", dependencies=[Depends(write_access)])
    def review(txn_id: str, body: ReviewIn, e: Engine = Depends(engine)):
        row = e.store.one("SELECT decision FROM transactions WHERE txn_id=?", (txn_id,))
        if row is None:
            raise HTTPException(404, "Payment not found.")
        e.review(txn_id, body.label, body.note)
        return {"ok": True}

    # ------------------------------------------------------------------ models
    @app.get("/api/models")
    def models(e: Engine = Depends(engine)):
        rows = e.store.query(
            "SELECT version, created_at, stage, traffic_pct, metrics, trained_on, parent, live_metrics "
            "FROM models ORDER BY created_at DESC"
        )
        for r in rows:
            if r["stage"] in ("champion", "shadow", "canary"):
                r["live_metrics"] = e.performance(r["version"], shadow=r["stage"] == "shadow")
        return {
            "items": rows,
            "comparison": e.compare_challenger(),
            "training": e.training,
            "training_status": e.training_status,
            "auto_retrain": e.auto_retrain,
            "auto_promote": e.auto_promote,
            "canary_steps": list(settings.canary_steps),
        }

    @app.post("/api/models/retrain", dependencies=[Depends(write_access)])
    def retrain(e: Engine = Depends(engine)):
        try:
            return {"version": e.retrain("manual")}
        except RuntimeError as err:
            raise HTTPException(409, str(err)) from err

    @app.post("/api/models/rollback", dependencies=[Depends(write_access)])
    def rollback(e: Engine = Depends(engine)):
        try:
            return {"champion": e.rollback()}
        except RuntimeError as err:
            raise HTTPException(409, str(err)) from err

    @app.post("/api/models/auto", dependencies=[Depends(write_access)])
    def auto(body: AutoIn, e: Engine = Depends(engine)):
        if body.auto_retrain is not None:
            e.auto_retrain = body.auto_retrain
        if body.auto_promote is not None:
            e.auto_promote = body.auto_promote
        return {"auto_retrain": e.auto_retrain, "auto_promote": e.auto_promote}

    @app.post("/api/models/{version}/stage", dependencies=[Depends(write_access)])
    def stage(version: str, body: StageIn, e: Engine = Depends(engine)):
        try:
            e.set_stage(version, body.stage, body.traffic_pct, reason="manual")
        except (RuntimeError, ValueError) as err:
            raise HTTPException(409, str(err)) from err
        return {"ok": True}

    # -------------------------------------------------------------- monitoring
    @app.get("/api/monitoring")
    def monitoring(e: Engine = Depends(engine)):
        out = e.monitoring()
        out["timeline"] = e.performance_timeline()
        out["labels"] = e.store.one(
            "SELECT COUNT(*) total, SUM(label IS NOT NULL) labeled, SUM(label_source='chargeback') chargebacks, "
            "SUM(label_source IN ('analyst','simulated_analyst')) reviewed FROM transactions"
        )
        return out

    # ------------------------------------------------------------------- rules
    @app.get("/api/rules")
    def list_rules(e: Engine = Depends(engine)):
        e.store.flush()
        recent = e.store.query("SELECT rule_hits FROM transactions ORDER BY seq DESC LIMIT 5000")
        counts: dict[str, int] = {}
        for r in recent:
            for h in r["rule_hits"]:
                counts[h["id"]] = counts.get(h["id"], 0) + 1
        return {
            "items": [r.to_dict() | {"hits_last_5000": counts.get(r.id, 0)} for r in e.rules],
            "fields": list(ALLOWED_FIELDS),
            "ops": list(OPS),
            "categories": list(CATEGORIES),
        }

    def _save_rules(e: Engine) -> None:
        now = time.time()
        with e.store.lock:
            e.store.execute("BEGIN")
            try:
                existing = {r["id"]: r["created_at"] for r in e.store.query("SELECT id, created_at FROM rules")}
                e.store.execute("DELETE FROM rules")
                for i, r in enumerate(e.rules):
                    e.store.execute(
                        "INSERT INTO rules (id, data, created_at, updated_at) VALUES (?,?,?,?)",
                        (r.id, json.dumps(r.to_dict()), existing.get(r.id, now + i * 1e-3), now),
                    )
                e.store.execute("COMMIT")
            except Exception:
                e.store.execute("ROLLBACK")
                raise

    @app.post("/api/rules", dependencies=[Depends(write_access)])
    def create_rule(body: dict, e: Engine = Depends(engine)):
        try:
            rule = validate(body)
        except RuleError as err:
            raise HTTPException(422, str(err)) from err
        rule.id = new_rule_id()
        with e.lock:
            if len(e.rules) >= 50:
                raise HTTPException(409, "Rule limit (50) reached.")
            e.rules.append(rule)
            _save_rules(e)
        e.store.event("rule", f"Rule created: {rule.name} ({rule.mode}).")
        return rule.to_dict()

    @app.put("/api/rules/{rule_id}", dependencies=[Depends(write_access)])
    def update_rule(rule_id: str, body: dict, e: Engine = Depends(engine)):
        try:
            rule = validate(body)
        except RuleError as err:
            raise HTTPException(422, str(err)) from err
        rule.id = rule_id
        with e.lock:
            idx = next((i for i, r in enumerate(e.rules) if r.id == rule_id), None)
            if idx is None:
                raise HTTPException(404, "Rule not found.")
            e.rules[idx] = rule
            _save_rules(e)
        e.store.event("rule", f"Rule updated: {rule.name} ({rule.mode}).")
        return rule.to_dict()

    @app.delete("/api/rules/{rule_id}", dependencies=[Depends(write_access)])
    def delete_rule(rule_id: str, e: Engine = Depends(engine)):
        with e.lock:
            before = len(e.rules)
            gone = [r for r in e.rules if r.id == rule_id]
            e.rules = [r for r in e.rules if r.id != rule_id]
            if len(e.rules) == before:
                raise HTTPException(404, "Rule not found.")
            _save_rules(e)
        e.store.event("rule", f"Rule deleted: {gone[0].name}.")
        return {"ok": True}

    @app.post("/api/rules/backtest")
    def backtest(body: dict, e: Engine = Depends(engine)):
        """Replay a rule over recent stored payments, using only known outcomes."""
        try:
            rule = validate(body)
        except RuleError as err:
            raise HTTPException(422, str(err)) from err
        rule.mode = "live"
        e.store.flush()
        rows = e.store.query(
            "SELECT txn_id, amount, country, merchant_category, channel, device_id, card_id, merchant_id, "
            "features, decision, label FROM transactions ORDER BY seq DESC LIMIT 10000"
        )
        hits = fraud = genuine = unknown = changed = 0
        fraud_amount = genuine_amount = 0.0
        examples = []
        for r in rows:
            ctx = {**r, **r["features"]}
            if not eval_rules([rule], ctx):
                continue
            hits += 1
            if r["label"] == 1:
                fraud += 1
                fraud_amount += r["amount"]
            elif r["label"] == 0:
                genuine += 1
                genuine_amount += r["amount"]
            else:
                unknown += 1
            if rule.action in ("block", "review") and r["decision"] == "allow":
                changed += 1
            elif rule.action == "allow" and r["decision"] != "allow":
                changed += 1
            if len(examples) < 5:
                examples.append(
                    {"txn_id": r["txn_id"], "amount": r["amount"], "decision": r["decision"], "label": r["label"]}
                )
        return {
            "scanned": len(rows),
            "hits": hits,
            "hit_rate": round(hits / len(rows), 5) if rows else 0,
            "known_fraud": fraud,
            "known_genuine": genuine,
            "unknown_outcome": unknown,
            "precision": round(fraud / (fraud + genuine), 4) if fraud + genuine else None,
            "fraud_amount": round(fraud_amount, 2),
            "genuine_amount": round(genuine_amount, 2),
            "would_change_decision": changed,
            "examples": examples,
        }

    # --------------------------------------------------------------- simulator
    @app.get("/api/simulator")
    def get_sim(e: Engine = Depends(engine)):
        return sim_state(e)

    @app.post("/api/simulator", dependencies=[Depends(write_access)])
    def control(body: SimControl, e: Engine = Depends(engine)):
        if body.running is not None:
            state.runner.running = body.running
        if body.rate is not None:
            state.runner.set_rate(body.rate)
        with e.lock:
            if body.attack:
                e.sim.start_attack()
                e.store.event("attack", "Simulated fraud attack started: a card-testing wave for 30 simulated minutes.")
            elif body.attack is False:
                e.sim.attack_until = 0.0
            if body.new_pattern is not None and body.new_pattern != e.sim.new_pattern:
                e.sim.set_new_pattern(body.new_pattern)
                e.store.event(
                    "attack",
                    "New fraud pattern switched "
                    + ("ON: a crypto mule ring the live model has never seen." if body.new_pattern else "off."),
                )
        return sim_state(e)

    # ------------------------------------------------------------------- score
    @app.post("/api/score")
    def score(body: ScoreIn, e: Engine = Depends(engine)):
        txn = body.model_dump()
        txn["ts"] = txn["ts"] or e.sim.clock
        txn["country"] = txn["country"].upper()
        txn["txn_id"] = "api_" + new_rule_id()[2:]
        return e.score_only(txn)

    # ------------------------------------------------------------------ events
    @app.get("/api/events")
    def events(limit: int = Query(40, ge=1, le=200), e: Engine = Depends(engine)):
        return {"items": e.store.query("SELECT id, ts, kind, message FROM events ORDER BY id DESC LIMIT ?", (limit,))}

    @app.get("/api/meta")
    def meta():
        return {"patterns": PATTERNS, "categories": list(CATEGORIES), "features": FEATURE_LABELS}

    @app.exception_handler(ValueError)
    async def value_error(_req: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    # ------------------------------------------------------------------ static
    if WEB.exists():
        app.mount("/static", StaticFiles(directory=WEB), name="static")

        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(WEB / "index.html")

    return app
