"""Online feature store.

The *same* code builds features for offline training and for live scoring, so there
is no training/serving skew. Features for a payment are computed from what the
platform knew *before* that payment arrived; the card's history is updated after.

Ground-truth fields (``is_fraud``, ``pattern``) are never read here.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

from .simulator import CATEGORIES

NUMERIC_FEATURES = (
    "amount",
    "log_amount",
    "amount_ratio",
    "txn_count_1m",
    "txn_count_10m",
    "txn_count_1h",
    "amount_sum_1h",
    "secs_since_last",
    "new_device",
    "new_country",
    "impossible_travel",
    "is_first_txn",
    "card_history",
    "card_present",
)
# Time of day is deliberately NOT a model feature. Retraining data covers only a few
# hours of live traffic, so a model given the hour learns "fraud happens at 14:00"
# and fails at 18:00 (we saw exactly this in testing). It is kept as context only.
CONTEXT_FEATURES = ("hour",)
CATEGORY_FEATURES = tuple(f"cat_{c}" for c in CATEGORIES)
FEATURE_NAMES = NUMERIC_FEATURES + CATEGORY_FEATURES

FEATURE_LABELS = {
    "amount": "Payment amount",
    "log_amount": "Payment amount",
    "amount_ratio": "Amount compared with this card's usual spend",
    "txn_count_1m": "Payments on this card in the last minute",
    "txn_count_10m": "Payments on this card in the last 10 minutes",
    "txn_count_1h": "Payments on this card in the last hour",
    "amount_sum_1h": "Total spent on this card in the last hour",
    "secs_since_last": "Time since this card's previous payment",
    "new_device": "Device never seen for this card",
    "new_country": "Country never seen for this card",
    "impossible_travel": "Country changed too fast since the last payment",
    "is_first_txn": "First payment ever seen for this card",
    "card_history": "How much history this card has",
    "hour": "Time of day",
    "card_present": "Card physically present (in-store)",
    **{f"cat_{c}": f"Merchant category: {c.replace('_', ' ')}" for c in CATEGORIES},
}

GLOBAL_AVG_AMOUNT = 50.0
NO_HISTORY_GAP = 7 * 86400.0


@dataclass
class CardState:
    recent: deque = field(default_factory=deque)  # (ts, amount) within the last hour
    devices: set = field(default_factory=set)
    countries: set = field(default_factory=set)
    n: int = 0
    amount_mean: float = 0.0
    last_ts: float | None = None
    last_country: str | None = None


class FeatureStore:
    def __init__(self) -> None:
        self.cards: dict[str, CardState] = {}

    def __len__(self) -> int:
        return len(self.cards)

    def compute(self, txn: dict) -> dict[str, float]:
        st = self.cards.get(txn["card_id"]) or CardState()
        ts = float(txn["ts"])
        amount = float(txn["amount"])
        c1m = c10m = c1h = 0
        sum1h = 0.0
        for t, a in st.recent:
            age = ts - t
            if age > 3600:
                continue
            c1h += 1
            sum1h += a
            if age <= 600:
                c10m += 1
            if age <= 60:
                c1m += 1
        gap = NO_HISTORY_GAP if st.last_ts is None else min(max(ts - st.last_ts, 0.0), NO_HISTORY_GAP)
        mean = st.amount_mean if st.n else GLOBAL_AVG_AMOUNT
        hour = int((ts % 86400) // 3600)
        f: dict[str, float] = {
            "amount": amount,
            "log_amount": math.log1p(amount),
            "amount_ratio": amount / max(mean, 1.0),
            "txn_count_1m": float(c1m),
            "txn_count_10m": float(c10m),
            "txn_count_1h": float(c1h),
            "amount_sum_1h": round(sum1h, 2),
            "secs_since_last": gap,
            "new_device": float(st.n > 0 and txn["device_id"] not in st.devices),
            "new_country": float(st.n > 0 and txn["country"] not in st.countries),
            "impossible_travel": float(
                st.last_country is not None and txn["country"] != st.last_country and gap < 7200
            ),
            "is_first_txn": float(st.n == 0),
            "card_history": float(min(st.n, 50)),
            "card_present": float(txn.get("channel") == "pos"),
            "hour": float(hour),
        }
        cat = txn.get("merchant_category")
        for c in CATEGORIES:
            f[f"cat_{c}"] = float(cat == c)
        return f

    def update(self, txn: dict) -> None:
        st = self.cards.get(txn["card_id"])
        if st is None:
            st = self.cards[txn["card_id"]] = CardState()
        ts = float(txn["ts"])
        amount = float(txn["amount"])
        st.recent.append((ts, amount))
        while st.recent and ts - st.recent[0][0] > 3600:
            st.recent.popleft()
        st.devices.add(txn["device_id"])
        st.countries.add(txn["country"])
        # Running mean, capped so one burst cannot rewrite a long history.
        st.n += 1
        w = 1.0 / min(st.n, 30)
        st.amount_mean += (amount - st.amount_mean) * w
        st.last_ts = ts
        st.last_country = txn["country"]

    def process(self, txn: dict) -> dict[str, float]:
        f = self.compute(txn)
        self.update(txn)
        return f


def vector(features: dict[str, float]) -> list[float]:
    return [float(features[name]) for name in FEATURE_NAMES]
