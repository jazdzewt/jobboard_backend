"""Testy zakładania konta kandydata (``/api/accounts``) bez prawdziwej bazy danych."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.main import app

client = TestClient(app)

CANDIDATE = {
    "email": "  Jan.Kowalski@Example.COM ",
    "password": "tajnehaslo123",
    "first_name": " Jan ",
    "last_name": "Kowalski",
}


def test_register_candidate_creates_account_and_profile(session) -> None:
    response = client.post("/api/accounts/register", json=CANDIDATE)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"id", "email", "role", "created_at"}
    assert body["email"] == "jan.kowalski@example.com"
    assert body["role"] == "candidate"

    user, profile = session.add_all.call_args.args[0]
    assert user.password_hash != CANDIDATE["password"]
    assert user.password_hash.startswith("$argon2")
    assert profile.user is user
    assert profile.first_name == "Jan"
    session.commit.assert_awaited_once()


def test_register_candidate_ignores_role_from_body(session) -> None:
    response = client.post("/api/accounts/register", json={**CANDIDATE, "role": "admin"})

    assert response.status_code == 200
    assert response.json()["role"] == "candidate"


def test_register_candidate_existing_email_returns_409(session_email_taken) -> None:
    response = client.post("/api/accounts/register", json=CANDIDATE)

    assert response.status_code == 409
    session_email_taken.commit.assert_not_awaited()


def test_register_race_on_unique_email_returns_409(session) -> None:
    session.commit.side_effect = IntegrityError("INSERT", {}, Exception("duplicate key"))

    response = client.post("/api/accounts/register", json=CANDIDATE)

    assert response.status_code == 409
    session.rollback.assert_awaited_once()


@pytest.mark.parametrize(
    "override",
    [
        {"email": "not-an-email"},
        {"password": "short"},
        {"password": "x" * 129},
        {"first_name": "   "},
    ],
)
def test_register_candidate_invalid_data_returns_422(session, override) -> None:
    response = client.post("/api/accounts/register", json={**CANDIDATE, **override})

    assert response.status_code == 422
    session.commit.assert_not_awaited()
