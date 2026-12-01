"""Latency and throughput benchmark for the decision path.

    python scripts/benchmark.py --payments 50000

Measures the time from receiving a payment to a decision (features, both models when
a challenger exists, rules, explanation). Fails (exit 1) if p99 exceeds the 50 ms budget.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fraudshield.config import Settings  # noqa: E402
from fraudshield.engine import Engine  # noqa: E402

BUDGET_MS = 50.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--payments", type=int, default=50000)
    ap.add_argument("--bootstrap", type=int, default=30000)
    args = ap.parse_args()

    with tempfile.TemporaryDirectory() as d:
        s = Settings(data_dir=Path(d), bootstrap_txns=args.bootstrap, auto_retrain=False, sim_autostart=False)
        e = Engine(s)
        e.start(progress=lambda m: print("  " + m))
        e.latencies.clear()
        e.latencies = type(e.latencies)(maxlen=args.payments)
        started = time.perf_counter()
        e.step(args.payments)
        e.store.flush()
        wall = time.perf_counter() - started
        lat = sorted(e.latencies)

        def pct(q: float) -> float:
            return lat[min(len(lat) - 1, int(q * len(lat)))]

        print(f"\nPayments scored : {len(lat):,}")
        print(f"Throughput      : {len(lat) / wall:,.0f} payments/s (single thread, incl. SQLite writes)")
        print(f"Latency p50     : {pct(0.50):.3f} ms")
        print(f"Latency p95     : {pct(0.95):.3f} ms")
        print(f"Latency p99     : {pct(0.99):.3f} ms")
        print(f"Latency max     : {lat[-1]:.3f} ms")
        e.store.close()
        if pct(0.99) > BUDGET_MS:
            print(f"FAIL: p99 above the {BUDGET_MS} ms budget")
            return 1
        print(f"OK: p99 within the {BUDGET_MS:.0f} ms budget")
        return 0


if __name__ == "__main__":
    sys.exit(main())
