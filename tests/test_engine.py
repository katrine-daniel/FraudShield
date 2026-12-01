"""Engine tests: decisions, latency, labels, and the full model lifecycle."""

import time

import pytest


def test_bootstrap_model_is_useful(engine):
    m = engine.train_metrics["v1"]
    assert m["auc"] > 0.95
    assert m["recall"] > 0.7 and m["precision"] > 0.7


def test_scoring_is_fast_and_decides(engine):
    engine.step(3000)
    s = engine.stats()
    assert s["total"] >= 3000
    assert s["latency"]["p99"] < 50  # the platform's latency budget, in ms
    assert s["decisions"]["block"] > 0
    assert s["fraud_caught"] / max(s["fraud_total"], 1) > 0.6


def test_blocked_payments_have_reasons(engine):
    engine.store.flush()
    rows = engine.store.query("SELECT reasons, decision FROM transactions WHERE decision='block' LIMIT 20")
    assert rows
    assert all(r["reasons"] for r in rows)


def test_score_only_does_not_change_history(engine):
    card = "card_99999"
    before = engine.features.cards.get(card)
    res = engine.score_only(
        {
            "txn_id": "x",
            "ts": engine.sim.clock,
            "card_id": card,
            "amount": 9000.0,
            "currency": "USD",
            "merchant_category": "electronics",
            "merchant_id": "m",
            "country": "NG",
            "device_id": "d",
            "channel": "web",
        }
    )
    assert res["decision"] in ("allow", "review", "block")
    assert engine.features.cards.get(card) is before


def test_labels_mature_but_reviews_wait(engine):
    engine.step(1500)
    engine.mature_labels()
    unlabeled_reviews = engine.store.scalar(
        "SELECT COUNT(*) FROM transactions WHERE decision='review' AND label IS NULL"
    )
    wrongly_labeled_reviews = engine.store.scalar(
        "SELECT COUNT(*) FROM transactions WHERE decision='review' AND label_source IN ('chargeback','no_dispute')"
    )
    assert wrongly_labeled_reviews == 0
    assert engine.store.scalar("SELECT COUNT(*) FROM transactions WHERE label IS NOT NULL") > 0
    if unlabeled_reviews:
        txn = engine.store.one("SELECT txn_id FROM transactions WHERE decision='review' AND label IS NULL")["txn_id"]
        assert engine.review(txn, "fraud", "looks bad")
        row = engine.store.one("SELECT label, label_source FROM transactions WHERE txn_id=?", (txn,))
        assert row == {"label": 1, "label_source": "analyst"}
    with pytest.raises(ValueError):
        engine.review("x", "maybe")


def test_lifecycle_detects_drift_retrains_and_promotes(engine):
    # The baseline is measured on normal traffic during start-up.
    assert "v1" in engine.baselines
    for _ in range(3):
        engine.step(1500)
        engine.mature_labels()
        assert engine.monitoring()["status"] != "drift"
    # A new fraud pattern the model never saw: recall must drop and drift must be flagged.
    engine.sim.set_new_pattern(True)
    for _ in range(8):
        engine.step(2000)
        engine.mature_labels()
        engine.auto_review()
    mon = engine.monitoring()
    assert mon["status"] == "drift", mon.get("recall_drop")

    v = engine.retrain("test")
    while engine.training:
        time.sleep(0.2)
    assert engine.challenger is not None and engine.challenger.version == v, engine.training_status
    assert engine.challenger_stage == "shadow"

    engine.auto_promote = True
    for _ in range(25):
        engine.step(1000)
        engine.mature_labels()
        engine.auto_review()
        engine.lifecycle_tick()
        if engine.champion.version == v:
            break
    assert engine.champion.version == v, engine.compare_challenger()
    stages = {r["version"]: r["stage"] for r in engine.store.query("SELECT version, stage FROM models")}
    assert stages["v1"] == "retired" and stages[v] == "champion"
    log = " ".join(r["message"] for r in engine.store.query("SELECT message FROM events"))
    assert "shadow" in log and "canary" in log and "promoted to champion" in log

    # Rollback restores the previous model.
    assert engine.rollback() == "v1"
    assert engine.champion.version == "v1"


def test_restart_restores_models_rules_and_history(engine, small_settings):
    from fraudshield.engine import Engine

    engine.store.flush()
    total = engine.stats()["total"]
    again = Engine(small_settings)
    again.start(progress=lambda *_: None)
    assert again.champion.version == engine.champion.version
    assert [r.id for r in again.rules] == [r.id for r in engine.rules]
    assert again.stats()["total"] == total
    assert len(again.features) > 1000  # card histories rebuilt from stored payments
    assert again.sim.clock > engine.sim.clock - 1
    again.step(200)
    again.store.close()
