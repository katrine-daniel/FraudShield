"""API tests through FastAPI's test client (simulator loop not started)."""

import dataclasses

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(small_settings, tmp_path_factory):
    from fraudshield.api import create_app

    s = dataclasses.replace(small_settings, data_dir=tmp_path_factory.mktemp("api-data"))
    app = create_app(s, start_runner=False)
    with TestClient(app) as c:
        c.app.state.fs.engine.step(2500)
        yield c


def test_health_and_stats(client):
    assert client.get("/health").json()["status"] == "ok"
    s = client.get("/api/stats").json()
    assert s["total"] >= 2500 and s["champion"] == "v1"
    assert len(s["series"]) == 120


def test_security_headers(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"


def test_transactions_and_detail(client):
    d = client.get("/api/transactions", params={"decision": "block", "limit": 5}).json()
    assert d["items"] and all(i["decision"] == "block" for i in d["items"])
    detail = client.get(f"/api/transactions/{d['items'][0]['txn_id']}").json()
    assert detail["contributions"] and detail["reasons"]
    assert client.get("/api/transactions/nope").status_code == 404
    assert client.get("/api/transactions", params={"limit": 999}).status_code == 422


def test_score_endpoint(client):
    r = client.post(
        "/api/score",
        json={
            "card_id": "card_00001",
            "amount": 4000,
            "merchant_category": "gift_cards",
            "country": "ng",
            "device_id": "dev_new",
            "channel": "web",
        },
    )
    body = r.json()
    assert r.status_code == 200 and body["decision"] in ("allow", "review", "block")
    assert body["latency_ms"] < 50
    assert client.post("/api/score", json={"card_id": "c", "amount": -1}).status_code == 422
    assert (
        client.post("/api/score", json={"card_id": "c", "amount": 1, "merchant_category": "weapons"}).status_code == 422
    )


def test_rules_crud_and_backtest(client):
    rule = {
        "name": "Test rule",
        "conditions": [{"field": "amount", "op": ">", "value": 3000}],
        "action": "review",
        "mode": "shadow",
    }
    bt = client.post("/api/rules/backtest", json=rule).json()
    assert bt["scanned"] > 0 and "hits" in bt
    created = client.post("/api/rules", json=rule).json()
    assert created["id"].startswith("r_")
    rule["mode"] = "live"
    assert client.put(f"/api/rules/{created['id']}", json=rule).json()["mode"] == "live"
    assert client.post("/api/rules", json={"name": "bad", "conditions": []}).status_code == 422
    assert client.delete(f"/api/rules/{created['id']}").status_code == 200
    assert client.delete(f"/api/rules/{created['id']}").status_code == 404


def test_reviews(client):
    q = client.get("/api/reviews").json()
    if q["items"]:
        tid = q["items"][0]["txn_id"]
        assert client.post(f"/api/reviews/{tid}", json={"label": "genuine"}).status_code == 200
    assert client.post("/api/reviews/x", json={"label": "maybe"}).status_code == 422
    assert client.post("/api/reviews/auto").status_code == 200


def test_models_and_simulator(client):
    m = client.get("/api/models").json()
    assert m["items"][0]["stage"] == "champion" and "artifact" not in m["items"][0]
    assert client.post("/api/models/rollback").status_code == 409  # v1 has no parent
    sim = client.post("/api/simulator", json={"rate": 50, "attack": True}).json()
    assert sim["rate"] == 50 and sim["attack"] is True
    assert client.post("/api/simulator", json={"rate": 5000}).status_code == 422
    assert client.get("/api/monitoring").status_code == 200


def test_token_protects_changes(small_settings, tmp_path_factory):
    from fraudshield.api import create_app

    s = dataclasses.replace(small_settings, data_dir=tmp_path_factory.mktemp("tok"), api_token="s3cret")
    with TestClient(create_app(s, start_runner=False)) as c:
        assert c.post("/api/simulator", json={"rate": 10}).status_code == 401
        assert c.post("/api/simulator", json={"rate": 10}, headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert (
            c.post("/api/simulator", json={"rate": 10}, headers={"Authorization": "Bearer s3cret"}).status_code == 200
        )
        assert c.get("/api/stats").status_code == 200  # reading stays open
