"""Synthetic payment stream.

Nothing here touches real cards or money. The generator produces realistic-looking
payments for a population of fictional cards, with a configurable share of fraud
patterns. Every payment carries the *ground truth* (``is_fraud`` and ``pattern``)
so the platform can measure itself. The scoring path never reads those two fields.

Time is simulated: one simulated day holds about ``txns_per_day`` payments no matter
how fast the stream is played back, so feature distributions stay stable when the
playback speed changes.
"""

from __future__ import annotations

import heapq
import itertools
import math
import random
from dataclasses import dataclass, field

CATEGORIES = (
    "grocery",
    "restaurants",
    "fashion",
    "electronics",
    "travel",
    "digital_goods",
    "gift_cards",
    "crypto",
    "fuel",
    "pharmacy",
)
HOME_COUNTRIES = (("IN", 45), ("US", 20), ("GB", 10), ("AE", 8), ("SG", 7), ("DE", 5), ("FR", 5))
TRAVEL_COUNTRIES = ("US", "GB", "AE", "SG", "DE", "FR", "TH", "JP", "IT", "ES")
RISKY_COUNTRIES = ("NG", "BR", "RU", "CN", "VN", "UA", "RO", "ID")
CHANNELS = ("app", "web", "pos")
# Relative activity per hour of the (simulated) day: quiet nights, busy evenings.
HOUR_PROFILE = (
    0.25,
    0.15,
    0.1,
    0.1,
    0.12,
    0.2,
    0.45,
    0.7,
    0.9,
    1.0,
    1.05,
    1.1,
    1.2,
    1.15,
    1.05,
    1.0,
    1.05,
    1.15,
    1.3,
    1.4,
    1.35,
    1.1,
    0.8,
    0.5,
)
_MEAN_PROFILE = sum(HOUR_PROFILE) / len(HOUR_PROFILE)

PATTERNS = {
    "card_testing": "Many tiny payments in a short burst from a new device (checking if a stolen card works)",
    "account_takeover": "New device and a new country at once, with a large purchase",
    "stolen_card_online": "Online purchase several times larger than usual, from a new device",
    "crypto_mule": "Known device and home country, but unusually large crypto purchases (new pattern)",
}

START_TS = 1_767_225_600.0  # 2026-01-01T00:00:00Z


@dataclass
class Card:
    card_id: str
    home: str
    devices: list[str]
    avg_amount: float
    categories: list[str]
    channel: str


@dataclass(order=True)
class _Scheduled:
    ts: float
    seq: int
    txn: dict = field(compare=False)


class Simulator:
    def __init__(
        self,
        seed: int = 7,
        n_cards: int = 20000,
        txns_per_day: int = 60000,
        start_ts: float = START_TS,
        fraud_rate: float = 0.012,
    ) -> None:
        self.rng = random.Random(seed)
        self.n_cards = n_cards
        self.step = 86400.0 / txns_per_day
        self.clock = start_ts
        self.base_fraud_rate = fraud_rate
        self.attack_until = 0.0
        self.new_pattern = False
        self._queue: list[_Scheduled] = []
        self._seq = itertools.count()
        self._txn_seq = itertools.count(1)
        self._cards: dict[int, Card] = {}
        self._seed = seed

    # ------------------------------------------------------------------ controls
    def start_attack(self, sim_seconds: float = 1800.0) -> None:
        """Launch a fraud attack: fraud share jumps for a while, mostly card testing."""
        self.attack_until = self.clock + sim_seconds

    @property
    def attack_active(self) -> bool:
        return self.clock < self.attack_until

    def set_new_pattern(self, on: bool) -> None:
        """Turn on a fraud pattern the first model never saw (used to show drift)."""
        self.new_pattern = on

    # ------------------------------------------------------------------- stream
    def next(self) -> dict:
        hour = int((self.clock % 86400) // 3600)
        rate = HOUR_PROFILE[hour] / _MEAN_PROFILE
        candidate = self.clock + self.rng.expovariate(rate / self.step)
        if self._queue and self._queue[0].ts <= candidate:
            item = heapq.heappop(self._queue)
            self.clock = max(self.clock, item.ts)
            item.txn["ts"] = self.clock
            return item.txn
        self.clock = candidate
        return self._new_txn()

    def take(self, n: int) -> list[dict]:
        return [self.next() for _ in range(n)]

    # ----------------------------------------------------------------- internals
    def _card(self, idx: int) -> Card:
        card = self._cards.get(idx)
        if card is None:
            r = random.Random(self._seed * 1_000_003 + idx)
            home = r.choices([c for c, _ in HOME_COUNTRIES], [w for _, w in HOME_COUNTRIES])[0]
            devices = [f"dev_{r.getrandbits(40):010x}" for _ in range(r.choice((1, 1, 2)))]
            avg = math.exp(r.gauss(math.log(45), 0.8))
            cats = r.sample(
                ["grocery", "restaurants", "fashion", "electronics", "travel", "fuel", "pharmacy", "digital_goods"],
                3,
            )
            card = Card(f"card_{idx:05d}", home, devices, round(avg, 2), cats, r.choice(CHANNELS))
            self._cards[idx] = card
        return card

    def _random_card(self) -> Card:
        return self._card(self.rng.randrange(self.n_cards))

    def _base(self, card: Card) -> dict:
        n = next(self._txn_seq)
        return {
            "txn_id": f"tx_{self._seed:02d}{n:09d}",
            "ts": self.clock,
            "card_id": card.card_id,
            "amount": 0.0,
            "currency": "USD",
            "merchant_category": "grocery",
            "merchant_id": "",
            "country": card.home,
            "device_id": card.devices[0],
            "channel": card.channel,
            "is_fraud": False,
            "pattern": "normal",
        }

    def _merchant(self, category: str) -> str:
        return f"m_{category}_{self.rng.randrange(400):03d}"

    def _new_device(self) -> str:
        return f"dev_{self.rng.getrandbits(40):010x}"

    def _schedule(self, txn: dict, ts: float) -> None:
        heapq.heappush(self._queue, _Scheduled(ts, next(self._seq), txn))

    def _new_txn(self) -> dict:
        rate = self.base_fraud_rate
        if self.new_pattern:  # a new fraud ring is operating on top of the usual fraud
            rate *= 2.0
        if self.attack_active:
            rate = 0.15
        if self.rng.random() < rate:
            return self._fraud()
        return self._normal()

    def _normal(self) -> dict:
        r = self.rng
        card = self._random_card()
        t = self._base(card)
        t["merchant_category"] = (
            r.choice(card.categories) if r.random() < 0.9 else r.choice(CATEGORIES[:7] + CATEGORIES[8:])
        )
        amount = math.exp(r.gauss(math.log(card.avg_amount), 0.55))
        t["device_id"] = r.choice(card.devices)
        channel = None
        roll = r.random()
        if roll < 0.03:  # travelling customer: new country, known device
            t["country"] = r.choice([c for c in TRAVEL_COUNTRIES if c != card.home])
            t["merchant_category"] = r.choice(("travel", "restaurants", "fashion", "electronics"))
            if r.random() < 0.3:
                amount *= r.uniform(2, 6)
        elif roll < 0.07:  # bought a new phone: new device, home country
            new = self._new_device()
            card.devices.append(new)
            t["device_id"] = new
            if r.random() < 0.35:  # ...and immediately buys something big or digital
                t["merchant_category"] = r.choice(("electronics", "digital_goods", "fashion", "gift_cards"))
                amount *= r.uniform(1.5, 7)
            channel = r.choice(("web", "app"))
        elif roll < 0.088:  # a genuine big purchase
            amount *= r.uniform(3, 12)
            t["merchant_category"] = r.choice(("electronics", "travel", "fashion", "gift_cards"))
        elif roll < 0.096:  # occasional genuine crypto purchase
            t["merchant_category"] = "crypto"
            amount *= r.uniform(1, 4)
        elif roll < 0.11:  # app-store style micro payments
            t["merchant_category"] = "digital_goods"
            amount = r.uniform(0.99, 9.99)
        if channel is None:
            channel = "app" if card.channel == "pos" and r.random() < 0.4 else card.channel
        t["channel"] = channel
        t["amount"] = round(max(amount, 1.0), 2)
        t["merchant_id"] = self._merchant(t["merchant_category"])
        return t

    def _fraud(self) -> dict:
        r = self.rng
        if self.attack_active:
            weights = {"card_testing": 0.7, "account_takeover": 0.2, "stolen_card_online": 0.1}
        else:
            weights = {"card_testing": 0.3, "account_takeover": 0.35, "stolen_card_online": 0.35}
        if self.new_pattern:
            weights = {k: v * 0.5 for k, v in weights.items()}
            weights["crypto_mule"] = 0.5
        pattern = r.choices(list(weights), list(weights.values()))[0]
        card = self._random_card()
        t = self._base(card)
        t["is_fraud"] = True
        t["pattern"] = pattern
        if pattern == "card_testing":
            dev = self._new_device()
            country = r.choice(RISKY_COUNTRIES) if r.random() < 0.5 else card.home
            t.update(device_id=dev, country=country, merchant_category="digital_goods", channel="web")
            t["amount"] = round(r.uniform(0.5, 5), 2)
            t["merchant_id"] = self._merchant("digital_goods")
            for _ in range(r.randint(5, 12)):
                follow = dict(t)
                follow["txn_id"] = f"tx_{self._seed:02d}{next(self._txn_seq):09d}"
                follow["amount"] = round(r.uniform(0.5, 5), 2)
                self._schedule(follow, self.clock + r.uniform(5, 150))
        elif pattern == "account_takeover":
            # Most takeovers come from abroad; some use a proxy in the customer's own country.
            country = r.choice(RISKY_COUNTRIES + TRAVEL_COUNTRIES[:3]) if r.random() < 0.75 else card.home
            t.update(
                device_id=self._new_device(),
                country=country,
                merchant_category=r.choice(("electronics", "gift_cards", "fashion", "travel")),
                channel=r.choice(("web", "app")),
            )
            t["amount"] = round(card.avg_amount * r.uniform(1.5, 15) + r.uniform(20, 300), 2)
            t["merchant_id"] = self._merchant(t["merchant_category"])
            if r.random() < 0.5:
                follow = dict(t)
                follow["txn_id"] = f"tx_{self._seed:02d}{next(self._txn_seq):09d}"
                follow["amount"] = round(t["amount"] * r.uniform(0.5, 1.2), 2)
                self._schedule(follow, self.clock + r.uniform(60, 900))
        elif pattern == "stolen_card_online":
            t.update(
                device_id=self._new_device(),
                merchant_category=r.choice(("electronics", "fashion", "gift_cards", "travel", "restaurants")),
                channel=r.choice(("web", "web", "app")),
            )
            t["amount"] = round(card.avg_amount * r.uniform(1.2, 6) + r.uniform(5, 120), 2)
            t["merchant_id"] = self._merchant(t["merchant_category"])
        else:  # crypto_mule: looks like the real customer, except what and how much
            t.update(device_id=r.choice(card.devices), merchant_category="crypto", channel="app")
            t["amount"] = round(card.avg_amount * r.uniform(3, 9) + r.uniform(30, 200), 2)
            t["merchant_id"] = self._merchant("crypto")
        return t
