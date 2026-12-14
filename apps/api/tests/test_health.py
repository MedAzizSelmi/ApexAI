from fastapi.testclient import TestClient

from apex_api import health
from apex_api.main import app

client = TestClient(app)

OK = {"status": "ok", "latency_ms": 1.0}
DOWN = {"status": "error", "error": "ConnectionError"}


def test_liveness():
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_version():
    response = client.get("/api/v1/version")
    assert response.status_code == 200
    assert response.json()["name"] == "apex-ai"


def test_readiness_all_ok(monkeypatch):
    monkeypatch.setattr(health, "check_database", lambda: OK)
    monkeypatch.setattr(health, "check_redis", lambda: OK)
    response = client.get("/api/v1/health/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_readiness_redis_down(monkeypatch):
    monkeypatch.setattr(health, "check_database", lambda: OK)
    monkeypatch.setattr(health, "check_redis", lambda: DOWN)
    response = client.get("/api/v1/health/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["redis"]["status"] == "error"
