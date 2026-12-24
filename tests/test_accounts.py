"""Testy zakładania konta kandydata (``/api/accounts``) bez prawdziwej bazy danych."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.main import app
from app.models.domain import OutboxKind, UserEntity, UserRole
from app.resources.constants import ACCOUNT_MAIL_RATE_LIMIT, DELETE_ACCOUNT_RATE_LIMIT
from app.security.passwords import hash_password
from app.services.accounts import REGISTRATION_ACCEPTED
from tests.conftest import BLACKLISTED_WORD, bearer, make_user, queued

client = TestClient(app)

CANDIDATE = {
    "email": "  Jan.Kowalski@Example.COM ",
    "password": "tajnehaslo123",
    "first_name": " Jan ",
    "last_name": "Kowalski",
}


def test_register_candidate_creates_account_and_profile(session) -> None:
    response = client.post("/api/accounts/register", json=CANDIDATE)

    assert response.status_code == 202
    assert response.json() == REGISTRATION_ACCEPTED

    user, profile = session.add_all.call_args.args[0]
    assert user.email == "jan.kowalski@example.com"
    assert user.role == UserRole.CANDIDATE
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

    assert response.status_code == 202
    assert session.add_all.call_args.args[0][0].role == UserRole.CANDIDATE


def test_register_existing_email_looks_the_same_and_notifies_owner(session) -> None:
    owner = make_user(UserRole.CANDIDATE, "hash")
    session.scalar.side_effect = [True, owner]

    response = client.post("/api/accounts/register", json=CANDIDATE)

    assert (response.status_code, response.json()) == (202, REGISTRATION_ACCEPTED)
    session.add_all.assert_not_called()
    assert queued(session) == [(OutboxKind.ACCOUNT_EXISTS_EMAIL, owner.id, owner.id, False)]
    session.commit.assert_awaited_once()


def test_register_existing_blocked_account_sends_nothing(session) -> None:
    session.scalar.side_effect = [True, make_user(UserRole.CANDIDATE, "hash", is_blocked=True)]

    assert client.post("/api/accounts/register", json=CANDIDATE).status_code == 202
    assert queued(session) == []


def test_register_race_on_unique_email_looks_the_same(session) -> None:
    owner = make_user(UserRole.CANDIDATE, "hash")
    session.scalar.side_effect = [False, owner]
    session.commit.side_effect = [IntegrityError("INSERT", {}, Exception("duplicate key")), None]

    response = client.post("/api/accounts/register", json=CANDIDATE)

    assert (response.status_code, response.json()) == (202, REGISTRATION_ACCEPTED)
    session.rollback.assert_awaited_once()
    assert queued(session)[-1] == (OutboxKind.ACCOUNT_EXISTS_EMAIL, owner.id, owner.id, False)


def test_mails_to_one_address_are_limited_across_endpoints(session) -> None:
    """Rejestracja i reset hasła nie mogą służyć do zasypywania cudzej skrzynki."""
    session.scalar = AsyncMock(return_value=make_user(UserRole.CANDIDATE, "hash"))
    responses = []
    for _ in range(ACCOUNT_MAIL_RATE_LIMIT):
        responses.append(client.post("/api/accounts/register", json=CANDIDATE))
        responses.append(
            client.post("/api/auth/forgot-password", json={"email": CANDIDATE["email"].strip()})
        )

    assert {response.status_code for response in responses} == {202}
    assert len(queued(session)) == ACCOUNT_MAIL_RATE_LIMIT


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


def test_delete_account_queues_ai_and_storage_cleanup_in_same_transaction(
    session, fake_ai_module_client, fake_storage
) -> None:
    user = _logged_in(session)

    assert _delete(user).status_code == 200

    assert queued(session) == [(OutboxKind.CANDIDATE, user.id, user.id, False)]
    session.commit.assert_awaited_once()
    # Robi to outbox, więc konto da się usunąć także bez modułu AI i magazynu.
    fake_ai_module_client.delete_all_cvs.assert_not_awaited()
    fake_storage.delete_prefix.assert_not_awaited()


def test_delete_account_wrong_password_returns_403(session) -> None:
    user = _logged_in(session)

    response = _delete(user, password="zlehaslo123")

    assert response.status_code == 403
    assert response.json() == {"detail": "Invalid password!"}
    session.execute.assert_not_awaited()
    assert queued(session) == []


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
