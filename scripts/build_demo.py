"""Build the static, in-browser demo (for GitHub Pages) into ``_site/``.

    python scripts/build_demo.py

It runs the real Python pipeline once:

1. Trains model v1 on a simulated day and measures its live baseline, exactly as the
   app does on first start.
2. Turns on the new "crypto mule" fraud pattern, plays live traffic until outcomes
   arrive, and retrains the challenger with the app's own retraining code.

Both models (trees, metrics, drift references) are written to ``_site/demo/models.json``.
The browser demo (``web/demo.js``) simulates payments and scores them with these exact
trees. A browser cannot run scikit-learn, so when the demo "retrains", it loads the
challenger produced here. The page says so.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fraudshield.config import Settings  # noqa: E402
from fraudshield.engine import Engine  # noqa: E402
from fraudshield.features import FEATURE_LABELS, FEATURE_NAMES  # noqa: E402
from fraudshield.rules import ALLOWED_FIELDS, DEFAULT_RULES, OPS  # noqa: E402
from fraudshield.simulator import CATEGORIES, PATTERNS  # noqa: E402


def model_entry(e: Engine, version: str) -> dict:
    m = e.store.one("SELECT * FROM models WHERE version=?", (version,))
    return {
        "artifact": m["artifact"],
        "metrics": m["metrics"],
        "reference": m["reference"],
        "trained_on": m["trained_on"],
    }


def main() -> None:
    out = ROOT / "_site"
    with tempfile.TemporaryDirectory() as d:
        s = Settings(data_dir=Path(d), auto_retrain=False, auto_promote=False, sim_autostart=False)
        e = Engine(s)
        e.start(progress=lambda m: print("  " + m))
        v1 = model_entry(e, "v1")
        v1["baseline"] = list(e.baselines["v1"])

        print("  Playing traffic with the new fraud pattern...")
        e.sim.set_new_pattern(True)
        for _ in range(20):
            e.step(2000)
            e.mature_labels()
            e.auto_review()
        print("  Retraining the challenger with the app's retraining code...")
        e._train_challenger("v2", "drift detected (new fraud pattern)")
        if e.challenger is None:
            raise SystemExit(f"Retraining failed: {e.training_status}")
        v2 = model_entry(e, "v2")
        e.store.close()

    if out.exists():
        shutil.rmtree(out)
    (out / "static").mkdir(parents=True)
    (out / "demo").mkdir()
    s = Settings(data_dir=Path(tempfile.gettempdir()))
    bundle = {
        "v1": v1,
        "challenger": v2,
        "feature_names": list(FEATURE_NAMES),
        "feature_labels": FEATURE_LABELS,
        "categories": list(CATEGORIES),
        "patterns": PATTERNS,
        "rules": DEFAULT_RULES,
        "fields": list(ALLOWED_FIELDS),
        "ops": list(OPS),
        "settings": {
            "block_threshold": s.block_threshold,
            "review_threshold": s.review_threshold,
            "label_delay_s": s.label_delay_s,
            "drift_window": s.drift_window,
            "psi_warn": s.psi_warn,
            "psi_alert": s.psi_alert,
            "recall_drop_alert": s.recall_drop_alert,
            "shadow_min_labeled": s.shadow_min_labeled,
            "canary_steps": list(s.canary_steps),
            "canary_step_txns": s.canary_step_txns,
            "min_labels_for_retrain": s.min_labels_for_retrain,
        },
    }
    (out / "demo" / "models.json").write_text(json.dumps(bundle, separators=(",", ":")), encoding="utf-8")

    web = ROOT / "web"
    for name in ("app.css", "app.js", "demo.js"):
        shutil.copy(web / name, out / "static" / name)
    html = (web / "index.html").read_text(encoding="utf-8")
    html = html.replace(
        '<script src="static/app.js"></script>',
        '<script src="static/demo.js"></script>\n<script src="static/app.js"></script>',
    )
    (out / "index.html").write_text(html, encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    size = (out / "demo" / "models.json").stat().st_size
    print(f"Demo built in {out} (models.json {size / 1024:.0f} KB)")
    print(f"  v1: AUC {v1['metrics']['auc']}, live baseline {v1['baseline'][0]:.0%} of attacks")
    print(f"  v2: AUC {v2['metrics']['auc']}, trained on {v2['trained_on']}")


if __name__ == "__main__":
    main()
