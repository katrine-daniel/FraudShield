import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(scope="session")
def small_settings(tmp_path_factory):
    """Settings for a fast engine: small bootstrap, short label delay."""
    from fraudshield.config import Settings

    d = tmp_path_factory.mktemp("fs-data")
    os.environ["FRAUDSHIELD_DATA_DIR"] = str(d)
    s = Settings(
        data_dir=d,
        bootstrap_txns=16000,
        label_delay_s=600,
        min_labels_for_retrain=500,
        shadow_min_labeled=300,
        canary_step_txns=100,
        auto_retrain=False,
        auto_promote=False,
        sim_autostart=False,
    )
    return s


@pytest.fixture(scope="session")
def engine(small_settings):
    from fraudshield.engine import Engine

    e = Engine(small_settings)
    e.start(progress=lambda *_: None)
    return e
