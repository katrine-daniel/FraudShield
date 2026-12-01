"""Background loop: plays the simulated payment stream through the engine and runs
housekeeping (flushing, label maturation, auto-retrain / auto-promote)."""

from __future__ import annotations

import threading
import time

from .engine import Engine


class Runner:
    def __init__(self, engine: Engine, rate: float = 25.0, autostart: bool = True) -> None:
        self.engine = engine
        self.rate = rate
        self.running = autostart
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.errors = 0
        self.last_error = ""

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True, name="simulator")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self.engine.store.flush()

    def set_rate(self, rate: float) -> None:
        self.rate = float(max(1.0, min(500.0, rate)))

    def _loop(self) -> None:
        tick = 0.1
        carry = 0.0
        last_house = last_life = time.monotonic()
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                if self.running:
                    carry += self.rate * tick
                    n = int(carry)
                    carry -= n
                    if n:
                        self.engine.step(n)
                now = time.monotonic()
                if now - last_house >= 1.0:
                    last_house = now
                    self.engine.store.flush()
                    self.engine.mature_labels()
                if now - last_life >= 5.0:
                    last_life = now
                    self.engine.lifecycle_tick()
            except Exception as e:  # never let the stream die silently
                self.errors += 1
                self.last_error = f"{type(e).__name__}: {e}"
                self.engine.store.event("error", f"Simulator loop error: {self.last_error}")
                time.sleep(1)
            self._stop.wait(max(0.0, tick - (time.monotonic() - started)))
