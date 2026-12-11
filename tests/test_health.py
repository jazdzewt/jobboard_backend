"""Testy endpointu ``/api/health`` bez prawdziwej bazy danych i ClamAV."""

from fastapi.testclient import TestClient

from app.api.routes import health as health_route
from app.main import app

client = TestClient(app)


async def _ok(*_):
    pass


async def _fail(*_):
    raise ConnectionError("connection refused")


def test_all_ok_returns_200(monkeypatch) -> None:
    monkeypatch.setattr(health_route, "_check_database", _ok)
    monkeypatch.setattr(health_route, "_check_clamav", _ok)
    monkeypatch.setattr(health_route, "_check_redis", _ok)

    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "checks": {"database": "ok", "clamav": "ok", "redis": "ok"},
    }


def test_database_error_returns_503(monkeypatch) -> None:
    monkeypatch.setattr(health_route, "_check_database", _fail)
    monkeypatch.setattr(health_route, "_check_clamav", _ok)
    monkeypatch.setattr(health_route, "_check_redis", _ok)

    response = client.get("/api/health")

    assert response.status_code == 503
    assert response.json() == {
        "status": "error",
        "checks": {"database": "error: connection refused", "clamav": "ok", "redis": "ok"},
    }


def test_clamav_error_returns_503(monkeypatch) -> None:
    monkeypatch.setattr(health_route, "_check_database", _ok)
    monkeypatch.setattr(health_route, "_check_clamav", _fail)
    monkeypatch.setattr(health_route, "_check_redis", _ok)

    response = client.get("/api/health")

    assert response.status_code == 503
    assert response.json() == {
        "status": "error",
        "checks": {"database": "ok", "clamav": "error: connection refused", "redis": "ok"},
    }


def test_redis_error_returns_503(monkeypatch) -> None:
    monkeypatch.setattr(health_route, "_check_database", _ok)
    monkeypatch.setattr(health_route, "_check_clamav", _ok)
    monkeypatch.setattr(health_route, "_check_redis", _fail)

    response = client.get("/api/health")

    assert response.status_code == 503
    assert response.json() == {
        "status": "error",
        "checks": {"database": "ok", "clamav": "ok", "redis": "error: connection refused"},
    }
