"""Central settings. Every value can be overridden with an environment variable."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default: str) -> str:
    return os.environ.get(f"FRAUDSHIELD_{name}", default)


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", str(ROOT / "data"))))
    host: str = field(default_factory=lambda: _env("HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(_env("PORT", "8000")))
    # Optional bearer token for every state-changing API call. Empty = local mode (no token).
    api_token: str = field(default_factory=lambda: _env("API_TOKEN", ""))
    seed: int = field(default_factory=lambda: int(_env("SEED", "7")))
    # Simulator
    sim_rate: float = field(default_factory=lambda: float(_env("SIM_RATE", "25")))
    sim_autostart: bool = field(default_factory=lambda: _env("SIM_AUTOSTART", "1") == "1")
    n_cards: int = 3000
    # Decisions
    block_threshold: int = 80
    review_threshold: int = 45
    # Labels arrive later in real life (chargebacks, customer disputes). Seconds of delay.
    # Simulated seconds. At the default playback speed a simulated day lasts ~40 minutes,
    # so 900 simulated seconds is roughly 25-40 real seconds.
    label_delay_s: float = field(default_factory=lambda: float(_env("LABEL_DELAY", "900")))
    # Monitoring / lifecycle
    drift_window: int = 6000
    psi_warn: float = 0.10
    psi_alert: float = 0.25
    recall_drop_alert: float = 0.15
    min_labels_for_retrain: int = 1500
    shadow_min_labeled: int = 600
    auto_retrain: bool = field(default_factory=lambda: _env("AUTO_RETRAIN", "1") == "1")
    auto_promote: bool = field(default_factory=lambda: _env("AUTO_PROMOTE", "1") == "1")
    canary_steps: tuple[int, ...] = (10, 50, 100)
    canary_step_txns: int = 400
    bootstrap_txns: int = 60000

    @property
    def db_path(self) -> Path:
        return self.data_dir / "fraudshield.db"


def load_settings() -> Settings:
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    return s
