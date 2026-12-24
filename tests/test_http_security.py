"""Testy limitu rozmiaru żądań, nagłówków, CORS, dokumentacji API i długości sekretów."""

import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings, settings
from app.main import app
from app.resources.constants import MAX_REQUEST_BYTES

client = TestClient(app)


def test_declared_too_large_body_is_rejected() -> None:
    response = client.post("/api/auth/login", content=b"x" * (MAX_REQUEST_BYTES + 1))

    assert response.status_code == 413
    # Także odpowiedź middleware'u ma nagłówki bezpieczeństwa.
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_streamed_body_is_not_read_past_limit() -> None:
    """Bez ``Content-Length`` (chunked) żądanie jest przerywane zaraz po limicie."""

    def body():
        yield b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n\r\n'
        for _ in range(50):
            yield b"x" * (1024 * 1024)

    headers = {"Content-Type": "multipart/form-data; boundary=b"}
    response = client.post("/api/cvs/process", content=body(), headers=headers)

    assert response.status_code == 413
    assert response.json() == {"detail": "Request body is too large!"}


def test_every_response_has_security_headers() -> None:
    headers = client.get("/api/constants").headers

    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["Strict-Transport-Security"] == "max-age=31536000"


def _preflight(origin: str):
    headers = {
        "Origin": origin,
        "Access-Control-Request-Method": "PATCH",
        "Access-Control-Request-Headers": "authorization",
    }
    return client.options("/api/accounts/profile", headers=headers)


def test_cors_allows_only_frontend() -> None:
    allowed = _preflight(settings.frontend_url.rstrip("/"))
    foreign = _preflight("https://evil.example")

    assert allowed.status_code == 200
    assert allowed.headers["Access-Control-Allow-Origin"] == settings.frontend_url.rstrip("/")
    assert "Access-Control-Allow-Credentials" not in allowed.headers
    assert foreign.status_code == 400
    assert "Access-Control-Allow-Origin" not in foreign.headers


@pytest.mark.parametrize("enabled", [False, True])
def test_api_docs_can_be_disabled(enabled) -> None:
    # Osobny proces, bo adresy dokumentacji ustala import aplikacji.
    code = "from app.main import app; print(app.docs_url, app.redoc_url, app.openapi_url)"
    result = subprocess.run(
        [sys.executable, "-c", code],
        env=os.environ | {"API_DOCS": str(enabled)},
        capture_output=True,
        text=True,
        check=True,
    )
    expected = "/docs /redoc /openapi.json" if enabled else "None None None"
    assert result.stdout.strip() == expected


@pytest.mark.parametrize("name", ["jwt_secret", "rate_limit_secret", "ai_api_key"])
def test_short_secret_is_rejected(name) -> None:
    with pytest.raises(ValidationError, match=name):
        Settings.model_validate({name: "x" * 31})
