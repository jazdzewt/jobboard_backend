"""Testy zakładania konta pracodawcy (``/api/employer/accounts``) bez prawdziwej bazy danych."""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.clients.ai_module import AIServiceError
from app.main import app
from app.models.domain import UserRole
from app.security.passwords import hash_password
from tests.conftest import BLACKLISTED_WORD, bearer, make_user

client = TestClient(app)

EMPLOYER = {
    "email": "hr@firma.pl",
    "password": "tajnehaslo123",
    "company_name": "Firma sp. z o.o.",
    "contact_email": "Kontakt@Firma.pl",
    "nip": "526-000-12-46",
}


def test_register_employer_creates_account_and_company(session) -> None:
    response = client.post("/api/employer/accounts/register", json=EMPLOYER)

    assert response.status_code == 200
    assert response.json()["role"] == "employer"

    user, company = session.add_all.call_args.args[0]
    assert company.owner is user
    assert company.name == "Firma sp. z o.o."
    assert company.contact_email == "kontakt@firma.pl"
    assert company.nip == "5260001246"


def test_register_employer_blacklisted_company_name_returns_422(session) -> None:
    body = {**EMPLOYER, "company_name": f"Firma {BLACKLISTED_WORD} sp. z o.o."}

    response = client.post("/api/employer/accounts/register", json=body)

    assert response.status_code == 422
    assert response.json() == {"detail": "Inappropriate content, word blacklisted!"}
    session.commit.assert_not_awaited()


def test_register_employer_without_nip(session) -> None:
    payload = {key: value for key, value in EMPLOYER.items() if key != "nip"}

    response = client.post("/api/employer/accounts/register", json=payload)

    assert response.status_code == 200
    _, company = session.add_all.call_args.args[0]
    assert company.nip is None


@pytest.mark.parametrize("nip", ["5260001245", "123", "52600012AB"])
def test_register_employer_invalid_nip_returns_422(session, nip) -> None:
    response = client.post("/api/employer/accounts/register", json={**EMPLOYER, "nip": nip})

    assert response.status_code == 422


@pytest.mark.parametrize("missing", ["contact_email", "company_name"])
def test_register_employer_missing_required_field_returns_422(session, missing) -> None:
    payload = {key: value for key, value in EMPLOYER.items() if key != missing}

    response = client.post("/api/employer/accounts/register", json=payload)

    assert response.status_code == 422


# --- usuwanie konta ---

PASSWORD_HASH = asyncio.run(hash_password(EMPLOYER["password"]))


def _delete(user, password: str = EMPLOYER["password"]):
    return client.request(
        "DELETE", "/api/employer/accounts/delete", json={"password": password}, headers=bearer(user)
    )


def test_delete_employer_account_removes_current_user(session) -> None:
    user = make_user(UserRole.EMPLOYER, PASSWORD_HASH)
    session.get = AsyncMock(return_value=user)

    response = _delete(user)

    assert response.status_code == 200
    statement = session.execute.call_args.args[0]
    assert str(statement).startswith("DELETE FROM users")
    assert list(statement.compile().params.values()) == [user.id]
    session.commit.assert_awaited_once()


def test_delete_employer_account_removes_offers_from_ai_before_db(
    session, fake_ai_module_client
) -> None:
    user = make_user(UserRole.EMPLOYER, PASSWORD_HASH)
    company_id = uuid4()
    session.get = AsyncMock(return_value=user)
    session.scalar = AsyncMock(return_value=company_id)
    calls: list[str] = []
    fake_ai_module_client.delete_all_offers.side_effect = lambda *_: calls.append("ai")
    session.execute.side_effect = lambda *_: calls.append("db")

    response = _delete(user)

    assert response.status_code == 200
    fake_ai_module_client.delete_all_offers.assert_awaited_once_with(company_id)
    assert calls == ["ai", "db"]


def test_delete_employer_account_without_company_skips_ai(session, fake_ai_module_client) -> None:
    user = make_user(UserRole.EMPLOYER, PASSWORD_HASH)
    session.get = AsyncMock(return_value=user)
    session.scalar = AsyncMock(return_value=None)

    response = _delete(user)

    assert response.status_code == 200
    fake_ai_module_client.delete_all_offers.assert_not_awaited()
    session.commit.assert_awaited_once()


def test_delete_employer_account_when_ai_module_down_keeps_account(
    session, fake_ai_module_client
) -> None:
    user = make_user(UserRole.EMPLOYER, PASSWORD_HASH)
    session.get = AsyncMock(return_value=user)
    session.scalar = AsyncMock(return_value=uuid4())
    fake_ai_module_client.delete_all_offers.side_effect = AIServiceError("connection refused")

    response = _delete(user)

    assert response.status_code == 503
    session.execute.assert_not_awaited()
    session.commit.assert_not_awaited()


def test_delete_employer_account_wrong_password_returns_403(session, fake_ai_module_client) -> None:
    user = make_user(UserRole.EMPLOYER, PASSWORD_HASH)
    session.get = AsyncMock(return_value=user)

    response = _delete(user, password="zlehaslo123")

    assert response.status_code == 403
    session.execute.assert_not_awaited()
    fake_ai_module_client.delete_all_offers.assert_not_awaited()


def test_delete_employer_account_as_candidate_returns_403(session) -> None:
    user = make_user(UserRole.CANDIDATE, PASSWORD_HASH)
    session.get = AsyncMock(return_value=user)

    response = _delete(user)

    assert response.status_code == 403
    session.execute.assert_not_awaited()
