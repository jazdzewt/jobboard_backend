"""Testy zmiany i resetu hasła (``/api/auth``) bez prawdziwej bazy i poczty."""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from app.config import settings
from app.main import app
from app.models.domain import OutboxKind, UserEntity, UserRole
from app.resources.constants import CHANGE_PASSWORD_RATE_LIMIT, FORGOT_PASSWORD_RATE_LIMIT
from app.security.passwords import hash_password, verify_password
from app.security.tokens import (
    TokenData,
    create_access_token,
    create_password_reset_token,
    decode_access_token,
    decode_password_reset_token,
)
from app.services.mails import password_reset_mail
from tests.conftest import bearer, make_user, queued

client = TestClient(app)

PASSWORD = "tajnehaslo123"
NEW_PASSWORD = "nowehaslo456"
PASSWORD_HASH = asyncio.run(hash_password(PASSWORD))


@pytest.fixture
def user(session) -> UserEntity:
    """Zalogowany użytkownik, któremu udaje się zmiana hasła (wersja 3 -> 4)."""
    user = make_user(UserRole.CANDIDATE, PASSWORD_HASH, token_version=3)
    session.get = AsyncMock(return_value=user)
    session.scalar = AsyncMock(return_value=4)
    return user


def _change(user: UserEntity, current: str = PASSWORD, new: str = NEW_PASSWORD):
    body = {"current_password": current, "new_password": new}
    return client.put("/api/auth/password", json=body, headers=bearer(user))


def _reset(token: str, new: str = NEW_PASSWORD):
    return client.post("/api/auth/reset-password", json={"token": token, "new_password": new})


def _forgot(email: str = "jan@example.com"):
    return client.post("/api/auth/forgot-password", json={"email": email})


def _assert_password_update(session, user_id, version: int) -> None:
    """``UPDATE`` zapisuje hash nowego hasła tylko przy niezmienionej wersji tokenów."""
    statement = session.scalar.call_args.args[0].compile(dialect=postgresql.dialect())
    assert "token_version=(users.token_version + " in str(statement)
    params = statement.params
    assert params["id_1"] == user_id
    assert params["token_version_2"] == version
    assert asyncio.run(verify_password(NEW_PASSWORD, params["password_hash"]))


# --- zmiana hasła ---


def test_change_password_saves_hash_and_returns_new_token(session, user) -> None:
    response = _change(user)

    assert response.status_code == 200
    assert decode_access_token(response.json()["access_token"]) == TokenData(user.id, 4)
    _assert_password_update(session, user.id, 3)
    session.commit.assert_awaited_once()


def test_change_password_with_wrong_current_returns_403(session, user) -> None:
    assert _change(user, current="zlehaslo123").status_code == 403
    session.scalar.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("new", [PASSWORD, "krotkie", "x" * 129])
def test_change_password_rejects_invalid_new_one(session, user, new) -> None:
    assert _change(user, new=new).status_code == 422
    session.scalar.assert_not_awaited()


def test_change_password_changed_meanwhile_returns_409(session, user) -> None:
    session.scalar = AsyncMock(return_value=None)
    assert _change(user).status_code == 409


def test_change_password_without_token_returns_401(session) -> None:
    body = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    assert client.put("/api/auth/password", json=body).status_code == 401


def test_change_password_rate_limit(session, user) -> None:
    for _ in range(CHANGE_PASSWORD_RATE_LIMIT):
        assert _change(user, current="zlehaslo123").status_code == 403
    assert _change(user).status_code == 429


def test_tokens_from_before_password_change_are_rejected(session, user) -> None:
    headers = {"Authorization": f"Bearer {create_access_token(user.id, 2)}"}

    assert client.get("/api/auth/me", headers=headers).status_code == 401
    assert client.get("/api/auth/me", headers=bearer(user)).status_code == 200


# --- prośba o link ---


def test_forgot_password_queues_mail(session) -> None:
    user = make_user(UserRole.EMPLOYER, "hash")
    session.scalar = AsyncMock(return_value=user)

    response = _forgot("  Jan@Example.COM ")

    assert response.status_code == 202
    assert queued(session) == [(OutboxKind.PASSWORD_RESET_EMAIL, user.id, user.id, False)]
    session.commit.assert_awaited_once()
    assert "jan@example.com" in session.scalar.call_args.args[0].compile().params.values()


def test_forgot_password_does_not_reveal_account(session) -> None:
    session.scalar = AsyncMock(return_value=make_user(UserRole.CANDIDATE, "hash"))
    existing = _forgot()
    session.add.reset_mock()

    for found in (None, make_user(UserRole.CANDIDATE, "hash", is_blocked=True)):
        session.scalar = AsyncMock(return_value=found)
        response = _forgot()
        assert (response.status_code, response.json()) == (202, existing.json())
        assert queued(session) == []


def test_forgot_password_rate_limit(session) -> None:
    session.scalar = AsyncMock(return_value=None)
    for _ in range(FORGOT_PASSWORD_RATE_LIMIT):
        assert _forgot().status_code == 202
    assert _forgot().status_code == 429


def test_reset_mail_contains_working_link(monkeypatch) -> None:
    monkeypatch.setattr(settings, "frontend_url", "https://jobboard.example/")
    user = make_user(UserRole.CANDIDATE, "hash", token_version=3)

    mail = password_reset_mail(user)

    assert mail["to"] == user.email
    link = next(word for word in mail["text"].split() if word.startswith("https://"))
    assert link in mail["html"]
    page, token = link.split("#token=")
    assert page == "https://jobboard.example/reset-password"
    assert decode_password_reset_token(token) == TokenData(user.id, 3)


# --- ustawienie nowego hasła ---


def test_reset_password_saves_new_hash(session, user) -> None:
    assert _reset(create_password_reset_token(user.id, 3)).status_code == 200
    _assert_password_update(session, user.id, 3)
    # Link przyszedł na adres konta, więc adres jest przy okazji potwierdzany.
    assert "email_verified_at=coalesce(" in str(session.scalar.call_args.args[0])
    session.commit.assert_awaited_once()


def test_reset_password_link_works_once(session, user) -> None:
    # Po użyciu wersja w bazie jest inna, więc UPDATE nie znajduje wiersza.
    session.scalar = AsyncMock(return_value=None)
    assert _reset(create_password_reset_token(user.id, 3)).status_code == 400


@pytest.mark.parametrize("token", ["zly-token", create_access_token(uuid4(), 0)])
def test_reset_password_rejects_other_tokens(session, token) -> None:
    session.scalar = AsyncMock()
    assert _reset(token).status_code == 400
    session.scalar.assert_not_awaited()


def test_reset_password_rejects_short_password(session, user) -> None:
    assert _reset(create_password_reset_token(user.id, 3), new="krotkie").status_code == 422


def test_reset_link_is_not_an_access_token(session, user) -> None:
    headers = {"Authorization": f"Bearer {create_password_reset_token(user.id, 3)}"}
    assert client.get("/api/auth/me", headers=headers).status_code == 401
