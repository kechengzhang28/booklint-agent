from fastapi.testclient import TestClient

from booklint.app import app

client = TestClient(app)


def test_health():
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"service": "booklint-agent", "status": "ok"}


def test_unknown_api():
    assert client.get("/api/missing").status_code == 404


def test_retired_workbench_routes():
    routes = app.openapi()["paths"]
    assert "/api/epub/validate" in routes
    assert "/api/books/{book_id}/compare" in routes
    for suffix in ("tools/{name}", "preview", "patches"):
        assert "/api/books/{book_id}/" + suffix not in routes
    assert not any(path.startswith("/api/dev/") for path in routes)
    assert "/api/epub/inspect" not in routes
    assert "/api/epub/revise" not in routes
