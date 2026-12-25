from fastapi.testclient import TestClient

from booklint.app import app

client = TestClient(app)


def test_health():
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"service": "booklint-agent", "status": "ok"}


def test_unknown_api():
    assert client.get("/api/missing").status_code == 404
