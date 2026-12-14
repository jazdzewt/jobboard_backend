"""Testy zakładania konta kandydata (``/api/accounts``) bez prawdziwej bazy danych."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.clients.ai_module import AIServiceError
from app.clients.storage import StorageError
from app.main import app
from app.models.domain import UserEntity, UserRole
from app.resources.constants import DELETE_ACCOUNT_RATE_LIMIT
from app.security.passwords import hash_password
from tests.conftest import BLACKLISTED_WORD, bearer, make_user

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


@pytest.mark.parametrize("field", ["first_name", "last_name"])
def test_register_candidate_blacklisted_name_returns_422(session, field) -> None:
    response = client.post(
        "/api/accounts/register", json={**CANDIDATE, field: BLACKLISTED_WORD.upper()}
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "Inappropriate content, word blacklisted!"}
    session.commit.assert_not_awaited()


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


# --- usuwanie konta ---

PASSWORD_HASH = asyncio.run(hash_password(CANDIDATE["password"]))


def _delete(user: UserEntity | None, password: str = CANDIDATE["password"], **kwargs):
    headers = bearer(user) if user else {}
    return client.request(
        "DELETE", "/api/accounts/delete", json={"password": password}, headers=headers, **kwargs
    )


def _logged_in(session, role: UserRole = UserRole.CANDIDATE, **overrides) -> UserEntity:
    user = make_user(role, PASSWORD_HASH, **overrides)
    session.get = AsyncMock(return_value=user)
    return user


def test_delete_account_removes_current_user(session) -> None:
    user = _logged_in(session)

    response = _delete(user)

    assert response.status_code == 200
    statement = session.execute.call_args.args[0]
    assert str(statement).startswith("DELETE FROM users")
    assert list(statement.compile().params.values()) == [user.id]
    session.commit.assert_awaited_once()


def test_delete_account_removes_data_from_ai_module_db_and_storage_in_order(
    session, fake_ai_module_client, fake_storage
) -> None:
    user = _logged_in(session)
    calls: list[str] = []
    fake_ai_module_client.delete_all_cvs.side_effect = lambda *_: calls.append("ai")
    session.commit.side_effect = lambda: calls.append("db")
    fake_storage.delete_prefix.side_effect = lambda *_: calls.append("storage") or 2

    response = _delete(user)

    assert response.status_code == 200
    # Moduł AI przed bazą (da się ponowić), pliki po commicie.
    assert calls == ["ai", "db", "storage"]
    fake_ai_module_client.delete_all_cvs.assert_awaited_once_with(user.id)
    fake_storage.delete_prefix.assert_awaited_once_with(f"cvs/{user.id}/")


def test_delete_account_when_ai_module_down_keeps_account(
    session, fake_ai_module_client, fake_storage
) -> None:
    user = _logged_in(session)
    fake_ai_module_client.delete_all_cvs.side_effect = AIServiceError("connection refused")

    response = _delete(user)

    assert response.status_code == 503
    session.execute.assert_not_awaited()
    session.commit.assert_not_awaited()
    fake_storage.delete_prefix.assert_not_awaited()


def test_delete_account_storage_failure_still_deletes_account(session, fake_storage) -> None:
    user = _logged_in(session)
    fake_storage.delete_prefix.side_effect = StorageError("connection refused")

    response = _delete(user)

    assert response.status_code == 200
    session.commit.assert_awaited_once()


def test_delete_account_wrong_password_returns_403(session, fake_ai_module_client) -> None:
    user = _logged_in(session)

    response = _delete(user, password="zlehaslo123")

    assert response.status_code == 403
    assert response.json() == {"detail": "Invalid password!"}
    session.execute.assert_not_awaited()
    fake_ai_module_client.delete_all_cvs.assert_not_awaited()


def test_delete_account_without_token_returns_401(session) -> None:
    response = _delete(None)

    assert response.status_code == 401
    session.execute.assert_not_awaited()


@pytest.mark.parametrize("role", [UserRole.EMPLOYER, UserRole.ADMIN])
def test_delete_candidate_account_with_other_role_returns_403(session, role) -> None:
    user = _logged_in(session, role)

    response = _delete(user)

    assert response.status_code == 403
    session.execute.assert_not_awaited()


def test_delete_account_blocked_user_returns_403(session) -> None:
    user = _logged_in(session, is_blocked=True)

    response = _delete(user)

    assert response.status_code == 403
    session.execute.assert_not_awaited()


def test_delete_account_requires_password(session) -> None:
    user = _logged_in(session)

    response = client.request("DELETE", "/api/accounts/delete", json={}, headers=bearer(user))

    assert response.status_code == 422


def test_delete_account_rate_limit(session) -> None:
    user = _logged_in(session)
    for _ in range(DELETE_ACCOUNT_RATE_LIMIT):
        assert _delete(user, password="zlehaslo123").status_code == 403

    response = _delete(user)

    assert response.status_code == 429
    session.execute.assert_not_awaited()
