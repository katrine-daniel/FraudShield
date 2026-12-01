"""Data drift: compare live feature distributions with the model's training data.

Uses the Population Stability Index (PSI). Rule of thumb used by credit-risk teams:
PSI < 0.10 stable, 0.10-0.25 moderate shift, > 0.25 significant shift.
"""

from __future__ import annotations

import bisect
import math

from .simulator import CATEGORIES

# "hour" and "secs_since_last" are deliberately not monitored: a short live window
# covers only part of a day, and both follow the daily rhythm, so they would always
# look different from a full day of training data (false alarms).
NUMERIC = ("log_amount", "amount_ratio", "txn_count_1h")
BINARY = ("new_device", "new_country", "impossible_travel", "card_present")
MONITORED = NUMERIC + BINARY + ("merchant_category",)
EPS = 1e-4


def category_of(features: dict) -> str:
    for c in CATEGORIES:
        if features.get(f"cat_{c}"):
            return c
    return "other"


def _quantile_edges(values: list[float], bins: int = 10) -> list[float]:
    s = sorted(values)
    if not s:
        return []
    edges = []
    for i in range(1, bins):
        q = s[min(len(s) - 1, int(len(s) * i / bins))]
        if not edges or q > edges[-1]:
            edges.append(q)
    return edges


def _numeric_hist(values: list[float], edges: list[float]) -> list[float]:
    counts = [0] * (len(edges) + 1)
    for v in values:
        counts[bisect.bisect_right(edges, v)] += 1
    n = max(len(values), 1)
    return [c / n for c in counts]


def _cat_hist(values: list[str], keys: list[str]) -> list[float]:
    counts = dict.fromkeys(keys, 0)
    for v in values:
        counts[v if v in counts else keys[-1]] += 1
    n = max(len(values), 1)
    return [counts[k] / n for k in keys]


def build_reference(rows: list[dict], scores: list[float] | None = None) -> dict:
    """rows: feature dicts from the training data. scores: 0-100 model scores."""
    ref: dict = {"n": len(rows), "features": {}}
    for name in NUMERIC:
        vals = [float(r[name]) for r in rows]
        edges = _quantile_edges(vals)
        ref["features"][name] = {"type": "numeric", "edges": edges, "p": _numeric_hist(vals, edges)}
    for name in BINARY:
        vals = [str(int(r[name])) for r in rows]
        ref["features"][name] = {"type": "cat", "keys": ["0", "1"], "p": _cat_hist(vals, ["0", "1"])}
    keys = list(CATEGORIES) + ["other"]
    ref["features"]["merchant_category"] = {
        "type": "cat",
        "keys": keys,
        "p": _cat_hist([category_of(r) for r in rows], keys),
    }
    if scores is not None:
        edges = [10, 20, 30, 40, 50, 60, 70, 80, 90]
        ref["score"] = {"type": "numeric", "edges": edges, "p": _numeric_hist(scores, edges)}
    return ref


def psi(expected: list[float], actual: list[float]) -> float:
    total = 0.0
    for e, a in zip(expected, actual, strict=False):
        e, a = max(e, EPS), max(a, EPS)
        total += (a - e) * math.log(a / e)
    return total


def compare(reference: dict, rows: list[dict], scores: list[float] | None = None) -> dict:
    """Return per-feature PSI with both distributions, for charts."""
    out = {}
    for name, spec in reference["features"].items():
        if spec["type"] == "numeric":
            actual = _numeric_hist([float(r[name]) for r in rows], spec["edges"])
            labels = _edge_labels(name, spec["edges"])
        elif name == "merchant_category":
            actual = _cat_hist([category_of(r) for r in rows], spec["keys"])
            labels = spec["keys"]
        else:
            actual = _cat_hist([str(int(r[name])) for r in rows], spec["keys"])
            labels = ["no", "yes"]
        out[name] = {"psi": round(psi(spec["p"], actual), 4), "expected": spec["p"], "actual": actual, "labels": labels}
    result = {"features": out}
    if scores is not None and "score" in reference:
        spec = reference["score"]
        actual = _numeric_hist(scores, spec["edges"])
        result["score"] = {
            "psi": round(psi(spec["p"], actual), 4),
            "expected": spec["p"],
            "actual": actual,
            "labels": _edge_labels("score", spec["edges"]),
        }
    return result


def _edge_labels(name: str, edges: list[float]) -> list[str]:
    def fmt(v: float) -> str:
        if name == "log_amount":
            return f"${math.expm1(v):,.0f}"
        if name == "secs_since_last":
            return f"{v / 3600:.1f}h"
        if name in ("amount_ratio",):
            return f"{v:.1f}x"
        return f"{v:g}"

    if not edges:
        return ["all"]
    labels = [f"< {fmt(edges[0])}"]
    labels += [f"{fmt(a)} to {fmt(b)}" for a, b in zip(edges, edges[1:], strict=False)]
    labels.append(f">= {fmt(edges[-1])}")
    return labels


def status(max_psi: float, warn: float, alert: float) -> str:
    if max_psi >= alert:
        return "drift"
    if max_psi >= warn:
        return "warning"
    return "stable"
