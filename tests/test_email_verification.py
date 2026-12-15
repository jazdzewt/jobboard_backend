"""Testy potwierdzania adresu e-mail (``/api/auth``) bez prawdziwej bazy i poczty."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.models.domain import OutboxKind, UserEntity, UserRole
from app.resources.constants import RESEND_VERIFICATION_RATE_LIMIT
from app.security.tokens import (
    create_access_token,
    create_email_verification_token,
    create_password_reset_token,
    decode_email_verification_token,
)
from app.services.mails import email_verification_mail
from tests.conftest import bearer, make_user, queued

client = TestClient(app)

UNVERIFIED = "Email address is not verified!"


def _logged_in(session, role: UserRole = UserRole.CANDIDATE, **overrides) -> UserEntity:
    user = make_user(role, "hash", **({"email_verified_at": None} | overrides))
    session.get = AsyncMock(return_value=user)
    return user


def _verify(token: str):
    return client.post("/api/auth/verify-email", json={"token": token})


def _resend(user: UserEntity):
    return client.post("/api/auth/resend-verification", headers=bearer(user))


# --- rejestracja ---


@pytest.mark.parametrize(
    ("url", "extra"),
    [
        ("/api/accounts/register", {"first_name": "Jan", "last_name": "Kowalski"}),
        (
            "/api/employer/accounts/register",
            {"company_name": "Firma", "contact_email": "kontakt@firma.pl"},
        ),
    ],
)
def test_registration_queues_verification_mail_in_same_transaction(session, url, extra) -> None:
    body = {"email": "jan@example.com", "password": "tajnehaslo123"} | extra

    response = client.post(url, json=body)

    assert response.status_code == 200
    assert response.json()["email_verified_at"] is None
    user = session.add_all.call_args.args[0][0]
    assert user.id is not None
    assert queued(session) == [(OutboxKind.EMAIL_VERIFICATION, user.id, user.id, False)]
    session.commit.assert_awaited_once()


def test_verification_mail_contains_working_link(monkeypatch) -> None:
    monkeypatch.setattr(settings, "frontend_url", "https://jobboard.example")
    user = make_user(UserRole.CANDIDATE, "hash")

    mail = email_verification_mail(user)

    assert mail["to"] == user.email
    link = next(word for word in mail["text"].split() if word.startswith("https://"))
    assert link in mail["html"]
    page, token = link.split("#token=")
    assert page == "https://jobboard.example/verify-email"
    assert decode_email_verification_token(token) == (user.id, user.email)


# --- potwierdzenie ---


def test_verify_email_sets_date(session) -> None:
    user = make_user(UserRole.CANDIDATE, "hash", email_verified_at=None)
    session.scalar = AsyncMock(return_value=user)

    assert _verify(create_email_verification_token(user.id, user.email)).status_code == 200

    assert user.email_verified_at is not None
    session.commit.assert_awaited_once()
    # Szukane po id i adresie z tokenu: link na stary adres nie potwierdzi nowego.
    params = session.scalar.call_args.args[0].compile().params.values()
    assert user.id in params and user.email in params


def test_verify_email_twice_keeps_first_date(session) -> None:
    verified_at = datetime(2026, 1, 1, tzinfo=UTC)
    user = make_user(UserRole.CANDIDATE, "hash", email_verified_at=verified_at)
    session.scalar = AsyncMock(return_value=user)

    assert _verify(create_email_verification_token(user.id, user.email)).status_code == 200
    assert user.email_verified_at == verified_at
    session.commit.assert_not_awaited()


def test_verify_email_of_missing_account_or_changed_email_returns_400(session) -> None:
    session.scalar = AsyncMock(return_value=None)
    assert _verify(create_email_verification_token(uuid4(), "a@example.com")).status_code == 400


@pytest.mark.parametrize(
    "token",
    ["zly-token", create_access_token(uuid4(), 0), create_password_reset_token(uuid4(), 0)],
)
def test_verify_email_rejects_other_tokens(session, token) -> None:
    session.scalar = AsyncMock()
    assert _verify(token).status_code == 400
    session.scalar.assert_not_awaited()


def test_verification_link_is_not_an_access_token(session) -> None:
    user = _logged_in(session)
    token = create_email_verification_token(user.id, user.email)

    response = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401


# --- ponowne wysłanie ---


def test_resend_queues_mail(session) -> None:
    user = _logged_in(session)

    assert _resend(user).status_code == 202
    assert queued(session) == [(OutboxKind.EMAIL_VERIFICATION, user.id, user.id, False)]
    session.commit.assert_awaited_once()


def test_resend_for_verified_returns_409(session) -> None:
    user = _logged_in(session, email_verified_at=datetime.now(UTC))

    assert _resend(user).status_code == 409
    assert queued(session) == []


def test_resend_without_token_returns_401(session) -> None:
    assert client.post("/api/auth/resend-verification").status_code == 401


def test_resend_rate_limit(session) -> None:
    user = _logged_in(session)
    for _ in range(RESEND_VERIFICATION_RATE_LIMIT):
        assert _resend(user).status_code == 202
    assert _resend(user).status_code == 429


# --- czego nie może niepotwierdzony użytkownik ---


@pytest.mark.parametrize(
    ("role", "url"),
    [
        (UserRole.CANDIDATE, "/api/cvs/process"),
        (UserRole.CANDIDATE, "/api/cvs/save"),
        (UserRole.EMPLOYER, "/api/employer/offers/process"),
        (UserRole.EMPLOYER, "/api/employer/offers/save"),
    ],
)
def test_unverified_user_cannot_add_cv_or_offer(session, role, url) -> None:
    user = _logged_in(session, role)

    response = client.post(url, headers=bearer(user))

    assert response.status_code == 403
    assert response.json() == {"detail": UNVERIFIED}


def test_unverified_user_can_use_account(session) -> None:
    user = _logged_in(session)

    response = client.get("/api/auth/me", headers=bearer(user))

    assert response.status_code == 200
    assert response.json()["email_verified_at"] is None
