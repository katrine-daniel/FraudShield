# FraudShield: real-time payment fraud detection

[![CI](https://github.com/katrine-daniel/FraudShield/actions/workflows/ci.yml/badge.svg)](https://github.com/katrine-daniel/FraudShield/actions/workflows/ci.yml)
[![Demo site](https://github.com/katrine-daniel/FraudShield/actions/workflows/pages.yml/badge.svg)](https://katrine-daniel.github.io/FraudShield/)

**▶ [Try the interactive demo](https://katrine-daniel.github.io/FraudShield/)**. It runs entirely in your browser, with nothing to install. Click **☣ Start a new fraud pattern** and watch the platform detect drift, retrain, and roll out a better model by itself.

The demo is a JavaScript port of the engine (`web/demo.js`). It scores payments with the real trees trained by the Python pipeline (`scripts/build_demo.py`). A browser cannot run scikit-learn, so the demo's "retrain" loads a challenger that the same pipeline trained ahead of time. The full app below trains it live.

FraudShield scores every card payment in **under a millisecond** and decides whether to **allow**, **review** or **block** it. Each decision comes with a reason, for example: *"new device, 34% of the risk"*. Analysts work a review queue, and their answers become training labels.

The platform also watches its own model. When fraudsters change tactics and the model starts missing fraud, FraudShield detects the drift and trains a new model. It tests that model in **shadow mode** on live traffic, then rolls it out gradually (canary 10% → 50% → 100%). If the new model is worse at any step, it is rejected. You can always roll back.

> **All data is simulated.** A built-in generator creates realistic payments for 20,000 fictional cards, including several fraud patterns. No real cards, money or personal data are involved.

| | |
|---|---|
| Decision latency (p99) | **0.65 ms** (budget: 50 ms) · `scripts/benchmark.py` |
| Throughput | **~1,750 payments/s** on one CPU thread, including database writes |
| Model | Gradient-boosted trees (scikit-learn), exported to JSON and scored by a dependency-free tree walker |
| Explanations | Exact per-feature contributions that add up to the model's score |
| Tests | 24 tests, including a full drift → retrain → shadow → canary → promote → rollback run |

## What you can do in the dashboard

| Screen | What it shows |
|---|---|
| **Live** | Payments per second, blocked and reviewed counts, fraud stopped, money protected, genuine customers blocked, and p99 latency. It also has a live payment feed and the simulator controls: start/pause, speed, **⚡ Launch fraud attack** and **☣ Start a new fraud pattern**. |
| **Payments** | Search and filter every scored payment by decision, outcome, merchant, risk or card. |
| **Payment detail** | Why the payment got its score: the top reasons with their share of the risk, every model contribution, rule hits, the card's earlier payments, and what the shadow model would have decided. |
| **Review queue** | Held payments waiting for a person. Mark each one **Fraud** or **Genuine**; your answers train the next model. |
| **Model monitoring** | Status (stable, warning or drift). Data drift per feature (PSI) with training-vs-live charts, the share of fraud caught over time against the live baseline, the false-alarm rate, and where the labels come from. |
| **Rules** | Write rules without code (for example `amount > 2000 AND new_device == 1 → review`). **Backtest** a rule on the last 10,000 payments before it goes live, or run it in shadow mode. |
| **Models & rollout** | Live model and challenger side by side on the same payments, the rollout steps, manual promote/reject/rollback, auto-retrain and auto-promote switches, the full model history, and feature importance. |
| **Scoring API** | Score any payment from a form or with `curl`; interactive API docs are at `/docs`. |

## Try the self-healing demo

1. Start the app (see below) and open the dashboard.
2. Click **☣ Start a new fraud pattern**. A "crypto mule" fraud ring starts operating. Its payments come from the customer's own country and known device, so the live model has never seen anything like it.
3. Optionally drag **Speed** to 200/s so things move faster.
4. Watch **Model monitoring**. The share of fraud attacks caught falls well below the baseline, and the status turns to **drift**.
5. Watch **Models & rollout**. A challenger is trained automatically and runs in shadow mode. Once enough outcomes have arrived, it is compared head to head with the live model. If it is clearly better, it moves through canary 10% → 50% → champion. If it is not (too few examples yet, or too many false alarms), it is rejected and a later retrain tries again.

**⚡ Launch fraud attack** is different: it sends a card-testing wave that the model already knows, so you can watch the block rate jump while the model holds.

## Run it

Requires Python 3.11+.

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
.\.venv\Scripts\python -m fraudshield
```

On macOS/Linux use `.venv/bin/...`. Then open <http://127.0.0.1:8000>.

The first start takes about a minute. FraudShield simulates a day of payments, trains model v1, then fast-forwards 12,000 live payments to measure the model's baseline. Later starts reuse the database in `./data`. Delete that folder to start over.

With Docker:

```powershell
docker compose up --build
```

### Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `FRAUDSHIELD_PORT` / `FRAUDSHIELD_HOST` | `8000` / `127.0.0.1` | Where the server listens |
| `FRAUDSHIELD_DATA_DIR` | `./data` | SQLite database and the bootstrap dataset |
| `FRAUDSHIELD_SIM_RATE` | `25` | Simulated payments per second at start-up |
| `FRAUDSHIELD_SIM_AUTOSTART` | `1` | Start streaming immediately |
| `FRAUDSHIELD_API_TOKEN` | *(empty)* | If set, every change (reviews, rules, models, simulator) needs `Authorization: Bearer <token>` |
| `FRAUDSHIELD_AUTO_RETRAIN` / `FRAUDSHIELD_AUTO_PROMOTE` | `1` / `1` | Lifecycle automation (also switchable in the UI) |
| `FRAUDSHIELD_LABEL_DELAY` | `900` | Simulated seconds before a payment's outcome is known |

## How it works

```mermaid
flowchart LR
    SIM[Payment simulator<br/>20,000 fictional cards] --> FS[Feature store<br/>per-card history]
    FS --> M1[Live model]
    FS --> M2[Challenger<br/>shadow / canary]
    FS --> R[Rules engine]
    M1 --> D{Decision<br/>allow / review / block<br/>+ reasons}
    R --> D
    M2 -. compared, decides only in canary .-> D
    D --> DB[(SQLite)]
    DB --> Q[Review queue] --> L[Labels]
    DB --> CB[Delayed outcomes<br/>chargebacks] --> L
    L --> MON[Monitoring<br/>PSI drift + live baseline z-test]
    MON -- drift --> TR[Retrain] --> M2
    M2 -- better on same payments --> M1
```

**Features.** One feature store serves both training and live scoring, so features are computed the same way in both (no training/serving skew). Each payment is scored only on what was known *before* it arrived. The 26 features include the amount compared with the card's usual spend, payment counts in the last 1/10/60 minutes, new device, new country, "impossible travel", card history, channel and merchant category. The simulator's ground truth (`is_fraud`, `pattern`) never reaches the model, and a test checks this.

**Model.** scikit-learn `GradientBoostingClassifier` (150 depth-3 trees). The fitted trees are exported to JSON and scored by a small pure-Python tree walker, which matches `predict_proba` to 1e-9 (a test checks this too). Explanations use path attribution. Internal node values are recomputed as leaf-weighted means, so the per-feature contributions add up *exactly* to the model's log-odds.

**Decision.** `score = model score (0–100) + live rule points`. Scores of 80+ are blocked and 45+ go to review. Rules can force `block`, `allow` or `review`. Shadow rules are recorded but never change a decision.

**Outcomes arrive late, as in real life.** A payment's simulated outcome (chargeback or no dispute) is known 15 simulated minutes after it happens. Reviewed payments are labeled by the analyst. Reviews nobody handles within 45 simulated minutes are resolved by a simulated analyst team. If they were left out, the metrics would hide exactly the fraud that was caught.

**Monitoring.** There are two signals:
- *Data drift.* The PSI of each monitored feature, live window against training data.
- *Performance drift.* The share of **fraud attacks** (compromised cards) caught, compared with the model's own **live baseline**. Drift needs both a 15-point drop and a two-proportion z-test with z ≥ 3, so normal noise does not trigger retraining.

**Lifecycle.** Retraining uses up to 30,000 rows of older history plus up to 60,000 recent live outcomes, with live rows weighted 3×. Metrics come from a time-ordered hold-out, and the model is then refitted on all rows. The new model must then beat the live model *on the same live payments* in shadow mode:
- it must catch at least as many attacks;
- its false-alarm rate may rise by at most 0.3 points;
- it needs a real gain: at least 2 points more attacks caught, or fewer false alarms.

Canary routing is a deterministic hash of the payment id, and every step re-checks the guardrail.

## Lessons found while building it

These came up during testing. They are the kind of issues real fraud teams run into:

- **Measuring recall per payment hides new fraud.** A 12-payment card-testing burst counts 12 times, which drowns out one missed $900 crypto purchase. Measuring per compromised card fixed it.
- **The model learned the clock.** With "hour of day" as a feature, a retrained model learned "this fraud happens at 14:00" from a few hours of data and failed later in the day. Time of day is now context only, not a model feature.
- **Live and offline metrics don't match.** Labels arrive late and bursts get cut at window edges, so the live model always looked worse than its test score. Drift is now measured against the model's own live baseline.
- **The newest data was in the hold-out set.** A time-ordered split put the new fraud pattern in the hold-out, so the model never learned it. Retraining now evaluates on the split and then refits on all rows; shadow mode is the real test.

## Project layout

```
fraudshield/
  simulator.py   synthetic payment stream with fraud patterns, attacks and a new-pattern switch
  features.py    online feature store (same code for training and serving)
  model.py       training, JSON tree export, fast scoring, exact explanations, metrics
  rules.py       validated rule language, default rules
  explain.py     human-readable reasons
  drift.py       PSI and reference distributions
  engine.py      decisions, labels, monitoring, retraining, shadow/canary/rollback
  store.py       SQLite (WAL) persistence
  runner.py      background stream and housekeeping loop
  api.py         FastAPI app: REST API, security headers, static dashboard
web/             dashboard (plain HTML/CSS/JS, no build step); demo.js = in-browser engine for the demo site
tests/           unit, engine lifecycle and API tests
scripts/         benchmark.py (latency budget), build_demo.py (builds the GitHub Pages demo)
```

## Security notes

- The server listens on `127.0.0.1` by default. Before exposing it, set `FRAUDSHIELD_API_TOKEN` and put it behind TLS.
- All inputs are validated: rule fields come from an allow-list, values have bounds and types, and SQL is parameterised.
- Responses carry a strict Content-Security-Policy (scripts only from the same origin), `X-Frame-Options: DENY`, `nosniff` and `no-referrer`.
- There are no card numbers anywhere, only opaque ids such as `card_01234`.

## Honest limitations

- This is a single-process demo. It uses SQLite and one scoring thread. A production system would use a streaming bus (Kafka or Kinesis), a shared feature store (Redis), a separate model-serving tier and a real model registry.
- All fraud patterns are synthetic. The numbers show that the *system* works; they say nothing about real-world fraud rates.
- The Docker image is built and smoke-tested in CI (GitHub Actions), not on a developer machine.
