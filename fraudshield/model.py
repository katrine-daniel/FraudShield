"""Fraud model: training with scikit-learn, fast scoring and per-payment explanations.

Training uses ``GradientBoostingClassifier``. The fitted trees are exported to a plain
JSON-friendly structure, and live scoring walks those trees directly. That keeps
scoring dependency-free and fast (well under a millisecond), and the exported model
can be stored in the database, diffed, and loaded by any other runtime.

Explanations use path attribution: every split on the path to a leaf moves the
prediction from the parent's expected value to the child's. Summing those moves per
feature gives contributions that add up *exactly* to the model's raw output.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

import numpy as np

from .features import FEATURE_LABELS, FEATURE_NAMES


@dataclass
class TreeModel:
    version: str
    base: float  # init raw score + sum of tree expectations (log-odds)
    learning_rate: float
    trees: list[dict]  # {"f": [...], "t": [...], "l": [...], "r": [...], "v": [...]}
    feature_names: tuple[str, ...]

    # ---------------------------------------------------------------- scoring
    def _walk(self, tree: dict, x: list[float]) -> tuple[int, list[tuple[int, float]]]:
        """Return (leaf index, [(feature, delta)...]) for one tree."""
        f, t, left, right, v = tree["f"], tree["t"], tree["l"], tree["r"], tree["v"]
        node = 0
        path = []
        while left[node] != -1:
            feat = f[node]
            # sklearn compares float32 features to float64 thresholds
            nxt = left[node] if float(np.float32(x[feat])) <= t[node] else right[node]
            path.append((feat, v[nxt] - v[node]))
            node = nxt
        return node, path

    def raw(self, x: list[float]) -> float:
        total = self.base
        lr = self.learning_rate
        for tree in self.trees:
            leaf, _ = self._walk(tree, x)
            total += lr * (tree["v"][leaf] - tree["v"][0])
        return total

    def probability(self, x: list[float]) -> float:
        return _sigmoid(self.raw(x))

    def explain(self, x: list[float]) -> tuple[float, dict[str, float]]:
        """Return (probability, {feature: log-odds contribution})."""
        total = self.base
        lr = self.learning_rate
        contrib = [0.0] * len(self.feature_names)
        for tree in self.trees:
            _, path = self._walk(tree, x)
            for feat, delta in path:
                contrib[feat] += lr * delta
                total += lr * delta
        named = {self.feature_names[i]: c for i, c in enumerate(contrib) if abs(c) > 1e-9}
        return _sigmoid(total), named

    # ------------------------------------------------------------ persistence
    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "base": self.base,
            "learning_rate": self.learning_rate,
            "trees": self.trees,
            "feature_names": list(self.feature_names),
        }

    @classmethod
    def from_dict(cls, d: dict) -> TreeModel:
        return cls(d["version"], d["base"], d["learning_rate"], d["trees"], tuple(d["feature_names"]))


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def _consistent_values(left: list, right: list, weights: list, values: list) -> list[float]:
    """Internal node values in sklearn's boosting trees are not consistent with the
    Newton-updated leaves, so recompute each as the weighted mean of its leaves.
    Nodes are numbered so that children always come after their parent."""
    out = values[:]
    for n in range(len(out) - 1, -1, -1):
        if left[n] != -1:
            wl, wr = weights[left[n]], weights[right[n]]
            out[n] = (out[left[n]] * wl + out[right[n]] * wr) / (wl + wr)
    return out


def export_sklearn(clf, version: str, feature_names=FEATURE_NAMES) -> TreeModel:
    """Convert a fitted binary GradientBoostingClassifier into a TreeModel."""
    prior = float(clf.init_.class_prior_[1])
    init_raw = math.log(prior / (1.0 - prior))
    lr = float(clf.learning_rate)
    trees = []
    expectation = 0.0
    for est in clf.estimators_[:, 0]:
        tr = est.tree_
        left = tr.children_left.tolist()
        right = tr.children_right.tolist()
        weights = tr.weighted_n_node_samples.tolist()
        values = tr.value[:, 0, 0].astype(float).tolist()
        consistent = _consistent_values(left, right, weights, values)
        expectation += lr * consistent[0]
        trees.append(
            {
                "f": [int(i) if i >= 0 else -1 for i in tr.feature.tolist()],
                "t": [float(t) for t in tr.threshold.tolist()],
                "l": left,
                "r": right,
                "v": consistent,
            }
        )
    return TreeModel(version, init_raw + expectation, lr, trees, tuple(feature_names))


def train(
    X: np.ndarray,
    y: np.ndarray,
    version: str,
    seed: int = 7,
    threshold: float = 0.5,
    weights: np.ndarray | None = None,
    refit: bool = False,
    cards: list | None = None,
) -> tuple[TreeModel, dict]:
    """Train on (X, y) with a time-ordered 80/20 split. Returns (model, metrics).

    ``threshold`` is the probability at which a payment is flagged (sent to review or
    blocked), so precision/recall match how the model is used live. ``weights`` lets
    retraining count recent payments more than old ones.

    With ``refit`` the metrics come from the 80/20 split, and the returned model is then
    refitted on all rows. Retraining needs this: the newest payments (where a new fraud
    pattern lives) would otherwise sit in the hold-out set and never be learned. The
    real out-of-sample test of a refitted model is shadow mode on live traffic.
    """
    from sklearn.ensemble import GradientBoostingClassifier

    def fit(Xf, yf, wf):
        clf = GradientBoostingClassifier(
            n_estimators=150, max_depth=3, learning_rate=0.1, subsample=0.8, random_state=seed
        )
        clf.fit(Xf, yf, sample_weight=wf)
        return clf

    started = time.perf_counter()
    n = len(y)
    cut = int(n * 0.8)
    X_tr, y_tr, X_te, y_te = X[:cut], y[:cut], X[cut:], y[cut:]
    clf = fit(X_tr, y_tr, None if weights is None else weights[:cut])
    model = export_sklearn(clf, version)
    p = np.array([model.probability(row) for row in X_te.tolist()])
    metrics = evaluate(
        y_te, p, threshold, amounts=X_te[:, FEATURE_NAMES.index("amount")], cards=None if cards is None else cards[cut:]
    )
    if refit:
        clf = fit(X, y, weights)
        model = export_sklearn(clf, version)
    metrics.update(
        recall_at_review=metrics["recall"],
        threshold=threshold,
        refit_on_all_rows=refit,
        train_rows=int(n if refit else cut),
        test_rows=int(n - cut),
        fraud_rate=round(float(y.mean()), 5),
        train_seconds=round(time.perf_counter() - started, 2),
        feature_importance=_importance(clf),
    )
    return model, metrics


def _importance(clf) -> list[dict]:
    pairs = sorted(zip(FEATURE_NAMES, clf.feature_importances_, strict=False), key=lambda kv: -kv[1])
    return [{"feature": k, "label": FEATURE_LABELS[k], "importance": round(float(v), 4)} for k, v in pairs[:10]]


def evaluate(
    y: np.ndarray,
    p: np.ndarray,
    threshold: float = 0.5,
    amounts: np.ndarray | None = None,
    cards: list | None = None,
) -> dict:
    y = np.asarray(y).astype(int)
    p = np.asarray(p, dtype=float)
    pred = p >= threshold
    tp = int(((pred == 1) & (y == 1)).sum())
    fp = int(((pred == 1) & (y == 0)).sum())
    fn = int(((pred == 0) & (y == 1)).sum())
    extra = {}
    if amounts is not None:
        amounts = np.asarray(amounts, dtype=float)
        fraud_amt = float(amounts[y == 1].sum())
        extra["amount_recall"] = round(float(amounts[(y == 1) & pred].sum()) / fraud_amt, 4) if fraud_amt else 0.0
    if cards is not None:  # share of compromised cards with at least one flagged fraud payment
        fraud_cards = {c for c, yy in zip(cards, y, strict=False) if yy}
        caught = {c for c, yy, pp in zip(cards, y, pred, strict=False) if yy and pp}
        extra["card_recall"] = round(len(caught) / len(fraud_cards), 4) if fraud_cards else 0.0
    return extra | {
        "auc": round(roc_auc(y, p), 4),
        "pr_auc": round(average_precision(y, p), 4),
        "precision": round(tp / (tp + fp), 4) if tp + fp else 0.0,
        "recall": round(tp / (tp + fn), 4) if tp + fn else 0.0,
        "positives": int(y.sum()),
        "rows": int(len(y)),
    }


def roc_auc(y: np.ndarray, p: np.ndarray) -> float:
    y = np.asarray(y).astype(int)
    pos = int(y.sum())
    neg = len(y) - pos
    if pos == 0 or neg == 0:
        return float("nan")
    order = np.argsort(p, kind="mergesort")
    ranks = np.empty(len(p))
    sorted_p = np.asarray(p)[order]
    i = 0
    while i < len(p):  # average ranks for ties
        j = i
        while j + 1 < len(p) and sorted_p[j + 1] == sorted_p[i]:
            j += 1
        ranks[order[i : j + 1]] = (i + j) / 2.0 + 1
        i = j + 1
    return float((ranks[y == 1].sum() - pos * (pos + 1) / 2) / (pos * neg))


def average_precision(y: np.ndarray, p: np.ndarray) -> float:
    y = np.asarray(y).astype(int)
    if y.sum() == 0:
        return float("nan")
    order = np.argsort(-np.asarray(p), kind="mergesort")
    ys = y[order]
    tp = np.cumsum(ys)
    precision = tp / np.arange(1, len(ys) + 1)
    return float((precision * ys).sum() / ys.sum())
