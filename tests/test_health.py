"""Testy endpointu ``/api/health`` bez prawdziwej bazy danych."""

from fastapi.testclient import TestClient

from app.api.routes import health as health_route
from app.main import app

client = TestClient(app)


async def _ok():
    pass


async def _fail():
    raise ConnectionError("connection refused")


def test_database_ok_returns_200(monkeypatch) -> None:
    monkeypatch.setattr(health_route, "_check_database", _ok)

    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok"}}


def test_database_error_returns_503(monkeypatch) -> None:
    monkeypatch.setattr(health_route, "_check_database", _fail)

    response = client.get("/api/health")

    assert response.status_code == 503
    assert response.json() == {
        "status": "error",
        "checks": {"database": "error: connection refused"},
    }
