"""SQLite persistence (WAL mode). One connection, guarded by a lock.

Only fictional, simulated payment data is stored. There are no card numbers: a card
is an opaque id such as ``card_01234``.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_id TEXT NOT NULL UNIQUE,
    ts REAL NOT NULL,
    card_id TEXT NOT NULL,
    amount REAL NOT NULL CHECK (amount >= 0),
    currency TEXT NOT NULL,
    merchant_category TEXT NOT NULL,
    merchant_id TEXT NOT NULL,
    country TEXT NOT NULL,
    device_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    truth_fraud INTEGER NOT NULL,
    pattern TEXT NOT NULL,
    features TEXT NOT NULL,
    score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 100),
    model_score INTEGER NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('allow','review','block')),
    model_version TEXT NOT NULL,
    route TEXT NOT NULL,
    reasons TEXT NOT NULL,
    rule_hits TEXT NOT NULL,
    shadow_version TEXT,
    shadow_score INTEGER,
    shadow_decision TEXT,
    latency_ms REAL NOT NULL,
    processed_at REAL NOT NULL,
    label INTEGER,
    label_source TEXT,
    labeled_at REAL,
    review_note TEXT
);
CREATE INDEX IF NOT EXISTS ix_txn_ts ON transactions(ts);
CREATE INDEX IF NOT EXISTS ix_txn_decision ON transactions(decision, label);
CREATE INDEX IF NOT EXISTS ix_txn_card ON transactions(card_id);
CREATE INDEX IF NOT EXISTS ix_txn_label ON transactions(label, ts);

CREATE TABLE IF NOT EXISTS models (
    version TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    stage TEXT NOT NULL CHECK (stage IN ('champion','shadow','canary','retired','candidate')),
    traffic_pct INTEGER NOT NULL DEFAULT 0,
    metrics TEXT NOT NULL,
    artifact TEXT NOT NULL,
    reference TEXT NOT NULL,
    trained_on TEXT NOT NULL,
    parent TEXT,
    live_metrics TEXT
);

CREATE TABLE IF NOT EXISTS rules (
    id TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    data TEXT
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

TXN_COLUMNS = (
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
    "truth_fraud",
    "pattern",
    "features",
    "score",
    "model_score",
    "decision",
    "model_version",
    "route",
    "reasons",
    "rule_hits",
    "shadow_version",
    "shadow_score",
    "shadow_decision",
    "latency_ms",
    "processed_at",
)
JSON_COLUMNS = {
    "features",
    "reasons",
    "rule_hits",
    "metrics",
    "artifact",
    "reference",
    "trained_on",
    "live_metrics",
    "data",
}


class Store:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.executescript(SCHEMA)
        self._pending: list[tuple] = []

    def close(self) -> None:
        with self.lock:
            self.flush()
            self.conn.close()

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _row(r: sqlite3.Row | None) -> dict | None:
        if r is None:
            return None
        d = dict(r)
        for k in JSON_COLUMNS & d.keys():
            if d[k] is not None:
                d[k] = json.loads(d[k])
        return d

    def query(self, sql: str, params: tuple | list = ()) -> list[dict]:
        with self.lock:
            return [self._row(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | list = ()) -> dict | None:
        with self.lock:
            return self._row(self.conn.execute(sql, params).fetchone())

    def scalar(self, sql: str, params: tuple | list = ()):
        with self.lock:
            r = self.conn.execute(sql, params).fetchone()
            return None if r is None else r[0]

    def execute(self, sql: str, params: tuple | list = ()) -> int:
        with self.lock:
            return self.conn.execute(sql, params).rowcount

    # ------------------------------------------------------------- transactions
    def add_txn(self, row: dict) -> None:
        values = []
        for c in TXN_COLUMNS:
            v = row.get(c)
            if c in JSON_COLUMNS:
                v = json.dumps(v, separators=(",", ":"))
            elif c == "truth_fraud":
                v = int(bool(v))
            values.append(v)
        with self.lock:
            self._pending.append(tuple(values))
            if len(self._pending) >= 200:
                self.flush()

    def flush(self) -> None:
        with self.lock:
            if not self._pending:
                return
            cols = ",".join(TXN_COLUMNS)
            marks = ",".join("?" * len(TXN_COLUMNS))
            self.conn.execute("BEGIN")
            try:
                self.conn.executemany(f"INSERT OR IGNORE INTO transactions ({cols}) VALUES ({marks})", self._pending)
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise
            self._pending.clear()

    def set_label(self, txn_id: str, label: int, source: str, note: str | None = None) -> bool:
        with self.lock:
            self.flush()
            n = self.conn.execute(
                "UPDATE transactions SET label=?, label_source=?, labeled_at=?, review_note=? WHERE txn_id=?",
                (int(label), source, time.time(), note, txn_id),
            ).rowcount
            return n == 1

    # -------------------------------------------------------------------- events
    def event(self, kind: str, message: str, data: dict | None = None) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT INTO events (ts, kind, message, data) VALUES (?,?,?,?)",
                (time.time(), kind, message, json.dumps(data) if data is not None else None),
            )

    # ---------------------------------------------------------------------- meta
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        v = self.scalar("SELECT value FROM meta WHERE key=?", (key,))
        return default if v is None else v

    def set_meta(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO meta (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
