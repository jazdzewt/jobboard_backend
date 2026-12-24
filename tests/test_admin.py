"""Testy panelu admina (``/api/admin``) bez bazy i modułu AI."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.clients.ai_module import AIServiceError
from app.main import app
from app.models.domain import (
    AdminActionEntity,
    AdminActionKind,
    CompanyApprovalStatus,
    CompanyEntity,
    OutboxEntity,
    OutboxKind,
    UserEntity,
    UserRole,
)
from app.services import admin as admin_service
from app.services import health as health_service
from tests.conftest import bearer, make_user, queued

client = TestClient(app)

URL = "/api/admin"
ENDPOINTS = [
    (method.upper(), path.replace("{user_id}", str(uuid4())).replace("{company_id}", str(uuid4())))
    for path, methods in app.openapi()["paths"].items()
    if path.startswith(URL)
    for method in methods
]


@pytest.fixture
def admin(session) -> UserEntity:
    """Zalogowany admin."""
    user = make_user(UserRole.ADMIN, "hash", email="admin@example.com")
    session.get = AsyncMock(return_value=user)
    session.execute = AsyncMock(return_value=MagicMock(all=MagicMock(return_value=[])))
    return user


def _company(owner: UserEntity, **overrides) -> CompanyEntity:
    fields = {
        "id": uuid4(),
        "owner_user_id": owner.id,
        "name": "Firma",
        "nip": "1234563218",
        "contact_email": "kontakt@firma.pl",
        "approval_status": CompanyApprovalStatus.PENDING,
    }
    return CompanyEntity(**(fields | overrides))


def _actions(session: MagicMock) -> list[AdminActionEntity]:
    added = [call.args[0] for call in session.add.call_args_list]
    return [entry for entry in added if isinstance(entry, AdminActionEntity)]


# --- dostęp ---


def test_panel_has_endpoints() -> None:
    assert len(ENDPOINTS) == 10


@pytest.mark.parametrize(("method", "path"), ENDPOINTS)
@pytest.mark.parametrize("role", [None, UserRole.CANDIDATE, UserRole.EMPLOYER])
def test_only_admin_has_access(session, method, path, role) -> None:
    headers = {}
    if role is not None:
        user = make_user(role, "hash")
        session.get = AsyncMock(return_value=user)
        headers = bearer(user)

    response = client.request(method, path, headers=headers, json={"reason": "x"})

    assert response.status_code == (401 if role is None else 403)
    session.commit.assert_not_awaited()


# --- blokowanie ---


@pytest.fixture
def user_details(monkeypatch, session) -> None:
    """Szczegóły konta po zmianie czyta osobne zapytanie, tu nieistotne."""

    async def get_user(db, user_id):
        user = make_user(UserRole.CANDIDATE, "hash", id=user_id)
        fields = admin_service._user_fields(user, None, None)
        return fields | {"cv_count": 0, "application_count": 0, "offer_count": 0}

    monkeypatch.setattr(admin_service, "get_user", get_user)


def _set_blocked(admin: UserEntity, user: UserEntity, action: str, body: dict | None):
    return client.put(f"{URL}/users/{action}/{user.id}", json=body, headers=bearer(admin))


@pytest.mark.parametrize("blocked", [True, False])
def test_block_and_unblock_employer(admin, session, user_details, blocked) -> None:
    user = make_user(UserRole.EMPLOYER, "hash", is_blocked=not blocked)
    offer_id, company_id = uuid4(), uuid4()
    session.scalar = AsyncMock(return_value=user)
    session.execute.return_value.all.return_value = [(offer_id, company_id)]

    response = _set_blocked(
        admin, user, "block" if blocked else "unblock", {"reason": "  Spam  "} if blocked else None
    )

    assert response.status_code == 200
    assert user.is_blocked is blocked
    # Moduł AI dowiaduje się o zmianie widoczności ofert przez outbox.
    assert queued(session) == [(OutboxKind.OFFER, offer_id, company_id, False)]
    (action,) = _actions(session)
    kind = AdminActionKind.BLOCK_USER if blocked else AdminActionKind.UNBLOCK_USER
    assert (action.action, action.admin_id, action.user_id) == (kind, admin.id, user.id)
    assert action.reason == ("Spam" if blocked else None)
    session.commit.assert_awaited_once()


def test_block_candidate_hides_active_cv(admin, session, user_details) -> None:
    user, cv_id = make_user(UserRole.CANDIDATE, "hash"), uuid4()
    session.scalar = AsyncMock(side_effect=[user, cv_id])

    assert _set_blocked(admin, user, "block", {"reason": "Spam"}).status_code == 200
    assert queued(session) == [(OutboxKind.CV, cv_id, user.id, False)]


@pytest.mark.parametrize(
    ("user", "status"),
    [
        (None, 404),
        (make_user(UserRole.ADMIN, "hash"), 409),
        (make_user(UserRole.CANDIDATE, "hash", is_blocked=True), 409),
    ],
)
def test_block_is_refused(admin, session, user, status) -> None:
    session.scalar = AsyncMock(return_value=user)
    target = user or make_user(UserRole.CANDIDATE, "hash")

    assert _set_blocked(admin, target, "block", {"reason": "Spam"}).status_code == status
    session.commit.assert_not_awaited()
    assert _actions(session) == []


@pytest.mark.parametrize("body", [None, {}, {"reason": "  "}, {"reason": "a\x00b"}])
def test_block_requires_reason(admin, session, body) -> None:
    user = make_user(UserRole.CANDIDATE, "hash")

    assert _set_blocked(admin, user, "block", body).status_code == 422


# --- firmy ---


def _decide(admin: UserEntity, session: MagicMock, row, action: str, body: dict | None = None):
    found = MagicMock(first=MagicMock(return_value=row))
    offers = MagicMock(all=MagicMock(return_value=[]))
    session.execute = AsyncMock(side_effect=[found, offers])
    return client.put(f"{URL}/companies/{action}/{uuid4()}", json=body, headers=bearer(admin))


def test_approve_company(admin, session) -> None:
    owner = make_user(UserRole.EMPLOYER, "hash")
    company = _company(
        owner, approval_status=CompanyApprovalStatus.REJECTED, rejection_reason="Zły NIP"
    )

    response = _decide(admin, session, (company, owner), "approve", {"reason": "NIP w REGON"})

    assert response.status_code == 200
    assert response.json()["approval_status"] == "approved"
    assert company.rejection_reason is None
    assert queued(session) == [
        (OutboxKind.COMPANY_DECISION_EMAIL, owner.id, owner.id, False),
    ]
    (action,) = _actions(session)
    assert (action.action, action.user_id) == (AdminActionKind.APPROVE_COMPANY, owner.id)
    assert (action.reason, action.company_name) == ("NIP w REGON", "Firma")


def test_reject_company_shows_reason(admin, session) -> None:
    owner = make_user(UserRole.EMPLOYER, "hash")
    company = _company(owner, approval_status=CompanyApprovalStatus.APPROVED)

    response = _decide(admin, session, (company, owner), "reject", {"reason": "Zły NIP"})

    assert response.json()["approval_status"] == "rejected"
    assert response.json()["rejection_reason"] == "Zły NIP"
    assert _actions(session)[0].action == AdminActionKind.REJECT_COMPANY


def test_company_with_unverified_owner_cannot_be_approved(admin, session) -> None:
    owner = make_user(UserRole.EMPLOYER, "hash", email_verified_at=None)
    company = _company(owner)

    assert _decide(admin, session, (company, owner), "approve").status_code == 409
    assert company.approval_status == CompanyApprovalStatus.PENDING
    session.commit.assert_not_awaited()


def test_decision_errors(admin, session) -> None:
    owner = make_user(UserRole.EMPLOYER, "hash")
    approved = _company(owner, approval_status=CompanyApprovalStatus.APPROVED)

    assert _decide(admin, session, None, "approve").status_code == 404
    assert _decide(admin, session, (approved, owner), "approve").status_code == 409
    assert _decide(admin, session, (_company(owner), owner), "reject", {}).status_code == 422


# --- stan modułów i zadań ---


@pytest.fixture
def checks(monkeypatch) -> dict[str, str]:
    result = {"database": "ok", "redis": "ok"}
    monkeypatch.setattr("app.api.routes.admin.check_services", AsyncMock(return_value=result))
    return result


def test_health_shows_both_modules(admin, checks, fake_ai_module_client) -> None:
    ok = client.get(f"{URL}/health", headers=bearer(admin))
    fake_ai_module_client.get_health.return_value = {"database": "ok", "llm": "timeout"}
    failing = client.get(f"{URL}/health", headers=bearer(admin))

    assert ok.json()["status"] == "ok"
    assert failing.status_code == 200
    assert failing.json() == {
        "status": "error",
        "backend": {"status": "ok", "checks": checks},
        "ai_module": {"status": "error", "checks": {"database": "ok", "llm": "timeout"}},
    }


def test_health_when_ai_module_is_down(admin, checks, fake_ai_module_client) -> None:
    fake_ai_module_client.get_health.side_effect = AIServiceError("connection refused")

    body = client.get(f"{URL}/health", headers=bearer(admin)).json()

    assert body["status"] == "error"
    assert body["backend"]["status"] == "ok"
    assert body["ai_module"] == {"status": "unavailable", "checks": {}}


def test_health_checks_are_named(monkeypatch) -> None:
    """Nazwy wyników zgadzają się ze sprawdzeniami uruchamianymi równolegle."""

    async def ok(*_):
        pass

    async def fail(*_):
        raise ConnectionError

    for name in ("database", "clamav", "storage"):
        monkeypatch.setattr(health_service, f"_check_{name}", ok)
    monkeypatch.setattr(health_service, "_check_redis", fail)

    assert asyncio.run(health_service.check_services(MagicMock(), MagicMock())) == {
        "database": "ok",
        "clamav": "ok",
        "redis": "error",
        "storage": "ok",
    }


def test_outbox_splits_mails_and_sync(admin, session) -> None:
    now = datetime.now(UTC)
    entry = OutboxEntity(
        id=7,
        kind=OutboxKind.EMAIL_VERIFICATION,
        entity_id=uuid4(),
        owner_id=uuid4(),
        created_at=now,
        available_at=now + timedelta(minutes=5),
        attempts=3,
        last_error="MailError('down')",
    )
    session.execute = AsyncMock(return_value=MagicMock(one=MagicMock(return_value=(5, 2))))
    session.scalars = AsyncMock(return_value=MagicMock(all=MagicMock(return_value=[entry])))

    body = client.get(f"{URL}/outbox", headers=bearer(admin)).json()

    assert (body["total"], body["mails"], body["sync"]) == (5, 2, 3)
    assert body["items"][0]["last_error"] == "MailError('down')"
