"""Testy endpointu ``/api/health`` bez prawdziwej bazy, ClamAV, Redisa i SeaweedFS."""

import pytest
from fastapi.testclient import TestClient

from app.api.routes import health as health_route
from app.main import app

client = TestClient(app)

_CHECKS = ("database", "clamav", "redis", "storage")


async def _ok(*_):
    pass


async def _fail(*_):
    raise ConnectionError("connection refused")


def _patch_checks(monkeypatch, failing: str | None = None) -> None:
    for name in _CHECKS:
        monkeypatch.setattr(health_route, f"_check_{name}", _fail if name == failing else _ok)


def test_all_ok_returns_200(monkeypatch) -> None:
    _patch_checks(monkeypatch)

    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "checks": dict.fromkeys(_CHECKS, "ok"),
    }


@pytest.mark.parametrize("failing", _CHECKS)
def test_single_failure_returns_503(monkeypatch, failing: str) -> None:
    _patch_checks(monkeypatch, failing)

    response = client.get("/api/health")

    assert response.status_code == 503
    assert response.json() == {
        "status": "error",
        "checks": dict.fromkeys(_CHECKS, "ok") | {failing: "error: connection refused"},
    }
