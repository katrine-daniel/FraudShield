"""Unit tests: simulator, features, model export, explanations, rules, drift."""

import math

import numpy as np
import pytest

from fraudshield import drift
from fraudshield.features import FEATURE_NAMES, FeatureStore, vector
from fraudshield.model import TreeModel, average_precision, export_sklearn, roc_auc
from fraudshield.rules import RuleError, validate
from fraudshield.simulator import Simulator


def test_simulator_is_deterministic_and_ordered():
    a = Simulator(seed=3).take(500)
    b = Simulator(seed=3).take(500)
    assert a == b
    ts = [t["ts"] for t in a]
    assert ts == sorted(ts)
    assert len({t["txn_id"] for t in a}) == 500


def test_simulator_fraud_share_and_attack():
    sim = Simulator(seed=4)
    normal = sim.take(20000)
    share = sum(t["is_fraud"] for t in normal) / len(normal)
    assert 0.005 < share < 0.06
    sim.start_attack(3600)
    attack = sim.take(3000)
    assert sum(t["is_fraud"] for t in attack) / len(attack) > share * 3


def test_new_pattern_only_when_enabled():
    sim = Simulator(seed=5)
    assert not any(t["pattern"] == "crypto_mule" for t in sim.take(20000))
    sim.set_new_pattern(True)
    assert any(t["pattern"] == "crypto_mule" for t in sim.take(20000))


def _txn(**kw):
    base = dict(
        card_id="c1", ts=1000.0, amount=50.0, device_id="d1", country="IN", merchant_category="grocery", channel="app"
    )
    base.update(kw)
    return base


def test_features_use_only_the_past():
    fs = FeatureStore()
    f1 = fs.process(_txn())
    assert f1["is_first_txn"] == 1 and f1["txn_count_1m"] == 0 and f1["new_device"] == 0
    f2 = fs.process(_txn(ts=1010.0, device_id="d2", country="NG", amount=500.0))
    assert f2["txn_count_1m"] == 1
    assert f2["new_device"] == 1 and f2["new_country"] == 1 and f2["impossible_travel"] == 1
    assert f2["amount_ratio"] == pytest.approx(10.0)
    assert f2["secs_since_last"] == pytest.approx(10.0)
    f3 = fs.process(_txn(ts=1010.0 + 7200, amount=50.0))
    assert f3["txn_count_1h"] == 0  # older payments dropped from the hour window


def test_features_ignore_ground_truth():
    fs1, fs2 = FeatureStore(), FeatureStore()
    a = fs1.compute(_txn(is_fraud=True, pattern="card_testing"))
    b = fs2.compute(_txn(is_fraud=False, pattern="normal"))
    assert a == b
    assert len(vector(a)) == len(FEATURE_NAMES)


def test_exported_model_matches_sklearn_and_explanations_add_up():
    from sklearn.ensemble import GradientBoostingClassifier

    rng = np.random.default_rng(0)
    X = rng.normal(size=(2000, len(FEATURE_NAMES)))
    y = ((X[:, 2] + X[:, 8] * 2 + rng.normal(size=2000)) > 2).astype(int)
    clf = GradientBoostingClassifier(n_estimators=40, max_depth=3, subsample=0.8, random_state=1).fit(X, y)
    m = export_sklearn(clf, "t")
    expected = clf.predict_proba(X[:300])[:, 1]
    got = np.array([m.probability(r) for r in X[:300].tolist()])
    assert np.max(np.abs(expected - got)) < 1e-9
    for row in X[:50].tolist():
        p, contrib = m.explain(row)
        z = m.base + sum(contrib.values())
        assert 1 / (1 + math.exp(-z)) == pytest.approx(p, abs=1e-12)
        assert p == pytest.approx(m.probability(row), abs=1e-12)
    again = TreeModel.from_dict(m.to_dict())
    assert again.probability(X[0].tolist()) == m.probability(X[0].tolist())


def test_metrics():
    y = np.array([0, 0, 1, 1])
    assert roc_auc(y, np.array([0.1, 0.4, 0.35, 0.8])) == pytest.approx(0.75)
    assert roc_auc(y, np.array([0.1, 0.2, 0.8, 0.9])) == 1.0
    assert average_precision(y, np.array([0.1, 0.2, 0.8, 0.9])) == 1.0


def test_rule_validation():
    r = validate({"name": "Big", "conditions": [{"field": "amount", "op": ">", "value": "100"}], "action": "review"})
    assert r.conditions[0]["value"] == 100.0
    assert r.matches({"amount": 150.0}) and not r.matches({"amount": 50.0})
    r2 = validate(
        {"name": "Risky", "conditions": [{"field": "country", "op": "in", "value": ["NG", "RU"]}], "action": "block"}
    )
    assert r2.matches({"country": "NG"}) and not r2.matches({"country": "IN"})
    for bad in (
        {"name": "", "conditions": [{"field": "amount", "op": ">", "value": 1}]},
        {"name": "x", "conditions": []},
        {"name": "x", "conditions": [{"field": "__class__", "op": ">", "value": 1}]},
        {"name": "x", "conditions": [{"field": "amount", "op": "~", "value": 1}]},
        {"name": "x", "conditions": [{"field": "amount", "op": ">", "value": "lots"}]},
        {"name": "x", "conditions": [{"field": "amount", "op": ">", "value": 1}], "points": 500},
    ):
        with pytest.raises(RuleError):
            validate(bad)


def test_psi():
    assert drift.psi([0.5, 0.5], [0.5, 0.5]) == 0
    assert drift.psi([0.5, 0.5], [0.9, 0.1]) > 0.25
    rows = [{**{k: 0.0 for k in FEATURE_NAMES}, "log_amount": float(i % 50), "cat_grocery": 1.0} for i in range(1000)]
    ref = drift.build_reference(rows)
    same = drift.compare(ref, rows)
    assert max(f["psi"] for f in same["features"].values()) < 1e-6
    shifted = [{**r, "cat_grocery": 0.0, "cat_crypto": 1.0} for r in rows]
    assert drift.compare(ref, shifted)["features"]["merchant_category"]["psi"] > 0.25
