"""Rules engine: analyst-written rules that sit next to the ML model.

A rule is a list of conditions joined by AND, plus an action:

* ``add_points``: add risk points (can be negative) to the model's 0-100 score
* ``review``: send to the analyst queue at least
* ``block``: always block
* ``allow``: always allow (for example, a trusted test merchant)

Rules in ``shadow`` mode are evaluated and recorded but never change a decision, so a
new rule can be watched on live traffic before it goes live.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .features import FEATURE_NAMES

TXN_FIELDS = ("amount", "country", "merchant_category", "channel", "device_id", "card_id", "merchant_id")
ALLOWED_FIELDS = tuple(dict.fromkeys(TXN_FIELDS + FEATURE_NAMES))
OPS = (">", ">=", "<", "<=", "==", "!=", "in", "not_in")
ACTIONS = ("add_points", "review", "block", "allow")
MODES = ("live", "shadow", "off")


class RuleError(ValueError):
    pass


@dataclass
class Rule:
    id: str
    name: str
    conditions: list[dict]
    action: str = "add_points"
    points: int = 0
    mode: str = "live"
    description: str = ""
    hits: int = field(default=0, compare=False)

    def matches(self, ctx: dict) -> bool:
        return all(_check(c, ctx) for c in self.conditions)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "conditions": self.conditions,
            "action": self.action,
            "points": self.points,
            "mode": self.mode,
            "description": self.description,
        }


def _check(cond: dict, ctx: dict) -> bool:
    left = ctx.get(cond["field"])
    op, right = cond["op"], cond["value"]
    if left is None:
        return False
    if op in ("in", "not_in"):
        values = right if isinstance(right, list) else [v.strip() for v in str(right).split(",")]
        found = str(left) in [str(v) for v in values]
        return found if op == "in" else not found
    if isinstance(left, (int, float)) and not isinstance(left, bool):
        try:
            right = float(right)
        except (TypeError, ValueError):
            return False
    else:
        left, right = str(left), str(right)
    if op == ">":
        return left > right
    if op == ">=":
        return left >= right
    if op == "<":
        return left < right
    if op == "<=":
        return left <= right
    if op == "==":
        return left == right
    return left != right


def validate(data: dict) -> Rule:
    name = str(data.get("name", "")).strip()
    if not name or len(name) > 80:
        raise RuleError("Rule name is required (max 80 characters).")
    conds = data.get("conditions") or []
    if not isinstance(conds, list) or not conds or len(conds) > 8:
        raise RuleError("A rule needs between 1 and 8 conditions.")
    clean = []
    for c in conds:
        if not isinstance(c, dict):
            raise RuleError("Each condition must be an object.")
        f, op, v = c.get("field"), c.get("op"), c.get("value")
        if f not in ALLOWED_FIELDS:
            raise RuleError(f"Unknown field: {f!r}.")
        if op not in OPS:
            raise RuleError(f"Unknown operator: {op!r}.")
        if v is None or (isinstance(v, str) and not v.strip()):
            raise RuleError(f"Condition on {f} needs a value.")
        if op in (">", ">=", "<", "<=") and f in FEATURE_NAMES + ("amount",):
            try:
                v = float(v)
            except (TypeError, ValueError) as e:
                raise RuleError(f"{f} {op} needs a number.") from e
        clean.append({"field": f, "op": op, "value": v})
    action = data.get("action", "add_points")
    if action not in ACTIONS:
        raise RuleError(f"Unknown action: {action!r}.")
    mode = data.get("mode", "live")
    if mode not in MODES:
        raise RuleError(f"Unknown mode: {mode!r}.")
    try:
        points = int(data.get("points", 0))
    except (TypeError, ValueError) as e:
        raise RuleError("Points must be a whole number.") from e
    if not -100 <= points <= 100:
        raise RuleError("Points must be between -100 and 100.")
    return Rule(
        id=str(data.get("id") or ""),
        name=name,
        conditions=clean,
        action=action,
        points=points if action == "add_points" else 0,
        mode=mode,
        description=str(data.get("description", ""))[:300],
    )


DEFAULT_RULES = [
    {
        "id": "r_velocity",
        "name": "Card testing burst",
        "description": "Five or more payments on one card within a minute.",
        "conditions": [{"field": "txn_count_1m", "op": ">=", "value": 4}],
        "action": "add_points",
        "points": 35,
        "mode": "live",
    },
    {
        "id": "r_travel",
        "name": "Impossible travel",
        "description": "The card was used in another country less than two hours ago.",
        "conditions": [{"field": "impossible_travel", "op": "==", "value": 1}],
        "action": "add_points",
        "points": 20,
        "mode": "live",
    },
    {
        "id": "r_big_new_device",
        "name": "Large payment from a new device",
        "description": "Over $2,000 from a device this card has never used: a person should look.",
        "conditions": [
            {"field": "amount", "op": ">", "value": 2000},
            {"field": "new_device", "op": "==", "value": 1},
        ],
        "action": "review",
        "points": 0,
        "mode": "live",
    },
    {
        "id": "r_giftcard_spree",
        "name": "Gift card spree",
        "description": "More than $1,000 of gift cards on one card in an hour (shadow: being evaluated).",
        "conditions": [
            {"field": "merchant_category", "op": "==", "value": "gift_cards"},
            {"field": "amount_sum_1h", "op": ">", "value": 1000},
        ],
        "action": "block",
        "points": 0,
        "mode": "shadow",
    },
]


def evaluate(rules: list[Rule], ctx: dict) -> list[Rule]:
    """Return every non-off rule that matches (live and shadow)."""
    return [r for r in rules if r.mode != "off" and r.matches(ctx)]
