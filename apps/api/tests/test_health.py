from fastapi.testclient import TestClient

from apex_api.main import app

client = TestClient(app)


def test_health():
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_version():
    response = client.get("/api/v1/version")
    assert response.status_code == 200
    assert response.json()["name"] == "apex-ai"
