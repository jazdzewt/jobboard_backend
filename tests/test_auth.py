"""Testy logowania (``/api/auth``) i zależności autoryzacji bez prawdziwej bazy danych."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import jwt
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.config import settings
from app.dependencies import require_role
from app.main import app
from app.models.domain import UserEntity, UserRole
from app.resources.constants import LOGIN_ACCOUNT_RATE_LIMIT
from app.security.passwords import hash_password
from app.security.rate_limit import login_rate_limit
from app.security.tokens import TokenData, create_access_token, decode_access_token

client = TestClient(app)

EMAIL = "jan@example.com"
PASSWORD = "tajnehaslo123"
PASSWORD_HASH = asyncio.run(hash_password(PASSWORD))


def _user(**overrides) -> UserEntity:
    fields = {
        "id": uuid4(),
        "email": EMAIL,
        "password_hash": PASSWORD_HASH,
        "role": UserRole.CANDIDATE,
        "is_blocked": False,
        "token_version": 0,
        "created_at": datetime.now(UTC),
    }
    return UserEntity(**(fields | overrides))


def _login(email: str = EMAIL, password: str = PASSWORD):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- logowanie ---


def test_login_returns_token_for_user(session) -> None:
    user = _user()
    session.scalar = AsyncMock(return_value=user)

    response = _login()

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert decode_access_token(body["access_token"]) == TokenData(user.id, 0)
    session.commit.assert_not_awaited()


def test_login_looks_up_normalized_email(session) -> None:
    session.scalar = AsyncMock(return_value=_user())

    _login(email="  Jan@Example.COM ")

    statement = session.scalar.call_args.args[0]
    assert EMAIL in statement.compile().params.values()


@pytest.mark.parametrize(
    "user, password",
    [
        (None, PASSWORD),  # brak konta
        ("user", "zlehaslo123"),  # złe hasło
    ],
)
def test_login_failure_returns_same_401(session, user, password) -> None:
    found = _user() if user else None
    session.scalar = AsyncMock(return_value=found)

    response = _login(password=password)

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid email or password!"}
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_login_blocked_account_returns_403(session) -> None:
    session.scalar = AsyncMock(return_value=_user(is_blocked=True))

    response = _login()

    assert response.status_code == 403


def test_login_blocked_account_with_wrong_password_returns_401(session) -> None:
    # Bez poprawnego hasła nie zdradzamy, że konto istnieje i jest zablokowane.
    session.scalar = AsyncMock(return_value=_user(is_blocked=True))

    response = _login(password="zlehaslo123")

    assert response.status_code == 401


def test_login_rehashes_outdated_password_hash(session) -> None:
    outdated_hash = PasswordHash((Argon2Hasher(time_cost=1),)).hash(PASSWORD)
    user = _user(password_hash=outdated_hash)
    session.scalar = AsyncMock(return_value=user)

    response = _login()

    assert response.status_code == 200
    new_hash = user.password_hash
    assert new_hash is not None
    assert new_hash != outdated_hash
    assert new_hash.startswith("$argon2id$")
    session.commit.assert_awaited_once()


def test_login_rate_limit(session) -> None:
    session.scalar = AsyncMock(return_value=None)
    # Różne konta, żeby nie zadziałał wcześniej limit na jedno konto.
    for i in range(login_rate_limit.limit):
        assert _login(email=f"jan{i}@example.com").status_code == 401

    response = _login()

    assert response.status_code == 429
    assert "Retry-After" in response.headers


def _login_from(ip: str, email: str = EMAIL, password: str = PASSWORD):
    body = {"email": email, "password": password}
    return TestClient(app, client=(ip, 50000)).post("/api/auth/login", json=body)


@pytest.mark.parametrize("exists", [True, False])
def test_login_limit_per_account_covers_all_ips(session, exists) -> None:
    """Limit działa z wielu IP, także dla adresu bez konta (nie zdradza, czy istnieje)."""
    session.scalar = AsyncMock(return_value=_user() if exists else None)
    for i in range(LOGIN_ACCOUNT_RATE_LIMIT):
        assert _login_from(f"10.0.0.{i}", password="zlehaslo123").status_code == 401

    response = _login_from("10.0.1.1", email=EMAIL.upper())

    assert response.status_code == 429
    assert "Retry-After" in response.headers


def test_successful_login_resets_account_limit(session) -> None:
    session.scalar = AsyncMock(return_value=_user())
    for i in range(2 * LOGIN_ACCOUNT_RATE_LIMIT):
        password = PASSWORD if i % 5 == 4 else "zlehaslo123"
        expected = 200 if password == PASSWORD else 401
        assert _login_from(f"10.0.0.{i}", password=password).status_code == expected


@pytest.mark.parametrize(
    "body",
    [
        {"email": "not-an-email", "password": PASSWORD},
        {"email": EMAIL},
        {"email": EMAIL, "password": "x" * 129},
    ],
)
def test_login_invalid_body_returns_422(session, body) -> None:
    response = client.post("/api/auth/login", json=body)

    assert response.status_code == 422
    session.scalar.assert_not_awaited()


# --- /me i get_current_user ---


def test_me_returns_current_user(session) -> None:
    user = _user()
    session.get = AsyncMock(return_value=user)

    response = client.get("/api/auth/me", headers=_bearer(create_access_token(user.id, 0)))

    assert response.status_code == 200
    assert response.json()["id"] == str(user.id)
    assert response.json()["email"] == EMAIL
    assert session.get.call_args.args == (UserEntity, user.id)


def test_me_without_token_returns_401(session) -> None:
    response = client.get("/api/auth/me")

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "token",
    [
        "not-a-jwt",
        # wygasły
        jwt.encode(
            {"sub": str(uuid4()), "exp": datetime.now(UTC) - timedelta(minutes=1)},
            settings.jwt_secret.get_secret_value(),
            "HS256",
        ),
        # podpisany innym kluczem
        jwt.encode(
            {"sub": str(uuid4()), "exp": datetime.now(UTC) + timedelta(minutes=5)},
            "inny-klucz-ktory-ma-co-najmniej-32-bajty",
            "HS256",
        ),
    ],
)
def test_me_with_invalid_token_returns_401(session, token) -> None:
    session.get = AsyncMock(return_value=_user())

    response = client.get("/api/auth/me", headers=_bearer(token))

    assert response.status_code == 401
    session.get.assert_not_awaited()


def test_me_for_deleted_account_returns_401(session) -> None:
    session.get = AsyncMock(return_value=None)

    response = client.get("/api/auth/me", headers=_bearer(create_access_token(uuid4(), 0)))

    assert response.status_code == 401


def test_me_for_blocked_account_returns_403(session) -> None:
    user = _user(is_blocked=True)
    session.get = AsyncMock(return_value=user)

    response = client.get("/api/auth/me", headers=_bearer(create_access_token(user.id, 0)))

    assert response.status_code == 403


# --- wylogowanie ---


def test_logout_all_invalidates_tokens(session) -> None:
    user = _user()
    session.get = AsyncMock(return_value=user)
    headers = _bearer(create_access_token(user.id, 0))

    assert client.post("/api/auth/logout-all", headers=headers).status_code == 200

    statement = session.execute.call_args.args[0]
    assert "token_version=(users.token_version + " in str(statement)
    assert user.id in statement.compile().params.values()
    session.commit.assert_awaited_once()

    # Stan po UPDATE w bazie: ten sam token już nie działa.
    user.token_version = 1
    assert client.get("/api/auth/me", headers=headers).status_code == 401


def test_logout_all_without_token_returns_401(session) -> None:
    assert client.post("/api/auth/logout-all").status_code == 401
    session.execute.assert_not_awaited()


# --- require_role ---


@pytest.mark.asyncio
async def test_require_role_allows_listed_roles() -> None:
    check = require_role(UserRole.EMPLOYER, UserRole.ADMIN)
    admin = _user(role=UserRole.ADMIN)

    assert await check(user=admin) is admin


@pytest.mark.asyncio
async def test_require_role_rejects_other_roles() -> None:
    check = require_role(UserRole.ADMIN)

    with pytest.raises(HTTPException) as error:
        await check(user=_user(role=UserRole.CANDIDATE))

    assert error.value.status_code == 403
