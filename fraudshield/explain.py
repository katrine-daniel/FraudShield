"""Turn model contributions and rule hits into reasons a person can read."""

from __future__ import annotations

from .features import FEATURE_LABELS


def describe_value(name: str, value: float) -> str:
    if name in ("amount", "amount_sum_1h"):
        return f"${value:,.2f}"
    if name == "log_amount":
        return "amount"
    if name == "amount_ratio":
        return f"{value:.1f}x usual"
    if name.startswith("txn_count"):
        return f"{int(value)} earlier"
    if name == "secs_since_last":
        if value >= 7 * 86400:
            return "no earlier payment"
        if value < 120:
            return f"{value:.0f} s ago"
        if value < 7200:
            return f"{value / 60:.0f} min ago"
        return f"{value / 3600:.1f} h ago"
    if name == "hour":
        return f"{int(value):02d}:00"
    if name == "card_history":
        return f"{int(value)} earlier payments"
    return "yes" if value else "no"


def merge(contrib: dict[str, float], features: dict[str, float]) -> dict[str, float]:
    """Fold log_amount into amount (same signal), and drop "not this merchant category"
    effects: "the merchant is not a travel agent" is true but not a useful reason."""
    merged = dict(contrib)
    if "log_amount" in merged:
        merged["amount"] = merged.get("amount", 0.0) + merged.pop("log_amount")
    return {k: v for k, v in merged.items() if not (k.startswith("cat_") and not features.get(k))}


def reasons(contrib: dict[str, float], features: dict[str, float], limit: int = 4) -> list[dict]:
    """Top features pushing the risk up, with each one's share of the upward push."""
    merged = merge(contrib, features)
    positive = {k: v for k, v in merged.items() if v > 0}
    total = sum(positive.values())
    out = []
    for name, c in sorted(positive.items(), key=lambda kv: -kv[1])[:limit]:
        if c < 0.05:
            break
        out.append(
            {
                "kind": "model",
                "feature": name,
                "label": FEATURE_LABELS.get(name, name),
                "value": describe_value(name, features.get(name, 0.0)),
                "impact": round(c, 3),
                "share": round(100 * c / total) if total else 0,
            }
        )
    return out


def lowering(contrib: dict[str, float], features: dict[str, float], limit: int = 3) -> list[dict]:
    """Features that pushed the risk down (shown on the payment detail page)."""
    merged = merge(contrib, features)
    neg = sorted(((k, v) for k, v in merged.items() if v < -0.05), key=lambda kv: kv[1])[:limit]
    return [
        {
            "kind": "model",
            "feature": k,
            "label": FEATURE_LABELS.get(k, k),
            "value": describe_value(k, features.get(k, 0.0)),
            "impact": round(v, 3),
        }
        for k, v in neg
    ]
