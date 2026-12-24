"""Testy pętli outboxa (``app.workers.outbox_worker``) na atrapach bazy, modułu AI i magazynu."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.exc import OperationalError

from app.clients.ai_module import AIServiceError, AIServiceResponseError
from app.clients.mail import MailError
from app.clients.storage import StorageError
from app.models.domain import (
    ApplicationEntity,
    CompanyApprovalStatus,
    CompanyEntity,
    CVFileEntity,
    JobOfferEntity,
    OutboxEntity,
    OutboxKind,
    UserRole,
)
from app.resources.constants import (
    OUTBOX_ALERT_ATTEMPTS,
    OUTBOX_RETRY_BASE_SECONDS,
    OUTBOX_RETRY_MAX_SECONDS,
    PASSWORD_RESET_TOKEN_MINUTES,
)
from app.workers import outbox_worker
from app.workers.outbox_worker import OutboxTargets, process_next, run_outbox
from tests.conftest import make_user
from tests.test_applications import MATCH

pytestmark = pytest.mark.asyncio


@pytest.fixture
def targets(fake_ai_module_client, fake_storage) -> OutboxTargets:
    return OutboxTargets(fake_ai_module_client, fake_storage, MagicMock(send=AsyncMock()))


@pytest.fixture
def db(monkeypatch) -> MagicMock:
    """Sesja workera; ``scalar`` i ``get`` ustawia ``_queue``."""
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=None)
    session.begin.return_value.__aenter__ = AsyncMock()
    session.begin.return_value.__aexit__ = AsyncMock(return_value=None)
    session.delete = AsyncMock()
    monkeypatch.setattr(outbox_worker, "AsyncSessionLocal", lambda: session)
    return session


def _queue(db: MagicMock, kind: OutboxKind, entity=None, scalars=(None,), attempts=0):
    """Jeden gotowy wpis; ``entity`` to rekord w bazie albo ``None``, gdy go nie ma."""
    entry = OutboxEntity(
        id=1,
        kind=kind,
        entity_id=uuid4(),
        owner_id=uuid4(),
        created_at=datetime.now(UTC),
        available_at=datetime.now(UTC),
        attempts=attempts,
    )
    # Kolejno: blokada nadawcy, wpis i wyniki zapytań samej obsługi wpisu.
    db.scalar = AsyncMock(side_effect=[True, entry, *scalars])
    db.get = AsyncMock(return_value=entity)
    return entry


def _offer(**overrides) -> JobOfferEntity:
    now = datetime.now(UTC)
    fields = {
        "title": "Python developer",
        "description": "Opis",
        "work_mode": "remote",
        "city": None,
        "contract_type": "b2b",
        "salary_min": 1000,
        "salary_max": 2000,
        "salary_currency": "PLN",
        "salary_period": "month",
        "status": "active",
        "active_from": now,
        "expires_at": now + timedelta(days=30),
    }
    return JobOfferEntity(**(fields | overrides))


# --- oferty ---


async def test_offer_state_is_sent_to_ai(db, targets) -> None:
    offer = _offer()
    entry = _queue(db, OutboxKind.OFFER, offer, scalars=(uuid4(),))
    targets.ai.get_offer_attributes.return_value = {
        "title": "Python developer",
        "description": "Opis",
    }

    assert await process_next(targets) is True

    ids = (entry.owner_id, entry.entity_id)
    targets.ai.set_offer_period.assert_awaited_once_with(
        *ids, active_from=offer.active_from, expires_at=offer.expires_at
    )
    targets.ai.set_offer_details.assert_awaited_once()
    assert targets.ai.set_offer_details.await_args.args[2]["salary_max"] == "2000.00"
    targets.ai.set_offer_inactive.assert_not_awaited()
    targets.ai.set_offer_active.assert_awaited_once_with(*ids)
    # Ta sama treść: bez niepotrzebnego liczenia dopasowań od nowa.
    targets.ai.update_offer_attributes.assert_not_awaited()
    db.delete.assert_awaited_once_with(entry)


async def test_closed_offer_is_deactivated_in_ai(db, targets) -> None:
    entry = _queue(db, OutboxKind.OFFER, _offer(status="closed"))

    await process_next(targets)

    targets.ai.set_offer_inactive.assert_awaited_once_with(entry.owner_id, entry.entity_id)


async def test_offer_of_blocked_or_unapproved_company_is_deactivated_in_ai(db, targets) -> None:
    entry = _queue(db, OutboxKind.OFFER, _offer(), scalars=(None,))

    await process_next(targets)

    targets.ai.set_offer_inactive.assert_awaited_once_with(entry.owner_id, entry.entity_id)
    targets.ai.set_offer_active.assert_not_awaited()


async def test_offer_text_is_restored_after_failed_edit(db, targets) -> None:
    entry = _queue(db, OutboxKind.OFFER, _offer())
    targets.ai.get_offer_attributes.return_value = {"title": "Nowy tytuł", "description": "Opis"}

    await process_next(targets)

    targets.ai.update_offer_attributes.assert_awaited_once_with(
        entry.owner_id, entry.entity_id, {"title": "Python developer"}
    )


async def test_offer_missing_in_db_is_deleted_from_ai(db, targets) -> None:
    entry = _queue(db, OutboxKind.OFFER, None)

    await process_next(targets)

    targets.ai.delete_offer.assert_awaited_once_with(entry.owner_id, entry.entity_id)
    targets.ai.set_offer_period.assert_not_awaited()
    db.delete.assert_awaited_once_with(entry)


async def test_deleting_offer_missing_in_ai_is_success(db, targets) -> None:
    entry = _queue(db, OutboxKind.OFFER, None)
    targets.ai.delete_offer.side_effect = AIServiceResponseError(404, "Offer not found!")

    await process_next(targets)

    db.delete.assert_awaited_once_with(entry)


async def test_existing_offer_missing_in_ai_is_retried(db, targets) -> None:
    """Moduł AI zapisuje ofertę w tle, więc zamknięcie tuż po /save może ją wyprzedzić."""
    entry = _queue(db, OutboxKind.OFFER, _offer(status="closed"))
    targets.ai.set_offer_inactive.side_effect = AIServiceResponseError(404, "Offer not found!")

    assert await process_next(targets) is True

    db.delete.assert_not_awaited()
    assert entry.attempts == 1


# --- CV ---


async def test_cv_missing_in_db_is_deleted_and_previous_one_reactivated(db, targets) -> None:
    active_id = uuid4()
    entry = _queue(db, OutboxKind.CV, None, scalars=(active_id, False))

    await process_next(targets)

    targets.ai.delete_cv.assert_awaited_once_with(entry.owner_id, entry.entity_id)
    targets.ai.set_cv_active.assert_awaited_once_with(entry.owner_id, active_id)


async def test_active_cv_of_blocked_candidate_is_deactivated_in_ai(db, targets) -> None:
    active_id = uuid4()
    entry = _queue(db, OutboxKind.CV, CVFileEntity(is_active=True), scalars=(active_id, True))

    await process_next(targets)

    targets.ai.set_cv_inactive.assert_awaited_once_with(entry.owner_id, active_id)
    targets.ai.set_cv_active.assert_not_awaited()


async def test_deleted_active_cv_leaves_no_active_one(db, targets) -> None:
    _queue(db, OutboxKind.CV, None)

    await process_next(targets)

    targets.ai.delete_cv.assert_awaited_once()
    targets.ai.set_cv_active.assert_not_awaited()


async def test_inactive_cv_is_deactivated_in_ai(db, targets) -> None:
    entry = _queue(db, OutboxKind.CV, CVFileEntity(is_active=False))

    await process_next(targets)

    targets.ai.set_cv_inactive.assert_awaited_once_with(entry.owner_id, entry.entity_id)
    targets.ai.delete_cv.assert_not_awaited()


async def test_file_of_missing_cv_is_deleted(db, targets) -> None:
    entry = _queue(db, OutboxKind.CV_FILE, None)

    await process_next(targets)

    targets.storage.delete.assert_awaited_once_with(f"cvs/{entry.owner_id}/{entry.entity_id}.pdf")


# --- konta ---


async def test_deleted_company_offers_are_removed_from_ai(db, targets) -> None:
    entry = _queue(db, OutboxKind.COMPANY, None)

    await process_next(targets)

    targets.ai.delete_all_offers.assert_awaited_once_with(entry.entity_id)


async def test_deleted_candidate_data_is_removed_from_ai_and_storage(db, targets) -> None:
    entry = _queue(db, OutboxKind.CANDIDATE, None)

    await process_next(targets)

    targets.ai.delete_all_cvs.assert_awaited_once_with(entry.entity_id)
    targets.storage.delete_prefix.assert_awaited_once_with(f"cvs/{entry.entity_id}/")


@pytest.mark.parametrize(
    ("kind", "entity"),
    [
        (OutboxKind.CV_FILE, CVFileEntity()),
        (OutboxKind.COMPANY, CompanyEntity()),
        (OutboxKind.CANDIDATE, make_user(UserRole.CANDIDATE, "hash")),
    ],
)
async def test_nothing_is_deleted_while_record_exists(db, targets, kind, entity) -> None:
    entry = _queue(db, kind, entity)

    await process_next(targets)

    targets.storage.delete.assert_not_awaited()
    targets.storage.delete_prefix.assert_not_awaited()
    targets.ai.delete_all_offers.assert_not_awaited()
    targets.ai.delete_all_cvs.assert_not_awaited()
    db.delete.assert_awaited_once_with(entry)


# --- mail z linkiem do resetu hasła ---


async def test_password_reset_mail_is_sent(db, targets) -> None:
    entry = _queue(db, OutboxKind.PASSWORD_RESET_EMAIL, make_user(UserRole.CANDIDATE, "hash"))

    await process_next(targets)

    targets.mail.send.assert_awaited_once()
    assert targets.mail.send.await_args.kwargs["to"] == "jan@example.com"
    db.delete.assert_awaited_once_with(entry)


async def test_password_reset_mail_is_retried(db, targets) -> None:
    entry = _queue(db, OutboxKind.PASSWORD_RESET_EMAIL, make_user(UserRole.CANDIDATE, "hash"))
    targets.mail.send.side_effect = MailError("down")

    await process_next(targets)

    assert entry.attempts == 1
    db.delete.assert_not_awaited()


async def test_stale_password_reset_mail_is_dropped(db, targets, caplog) -> None:
    entry = _queue(db, OutboxKind.PASSWORD_RESET_EMAIL, make_user(UserRole.CANDIDATE, "hash"))
    entry.created_at -= timedelta(minutes=PASSWORD_RESET_TOKEN_MINUTES + 1)

    await process_next(targets)

    targets.mail.send.assert_not_awaited()
    db.delete.assert_awaited_once_with(entry)
    assert caplog.records[-1].levelname == "ERROR"


@pytest.mark.parametrize("user", [None, make_user(UserRole.CANDIDATE, "hash", is_blocked=True)])
async def test_no_password_reset_mail_for_deleted_or_blocked_user(db, targets, user) -> None:
    entry = _queue(db, OutboxKind.PASSWORD_RESET_EMAIL, user)

    await process_next(targets)

    targets.mail.send.assert_not_awaited()
    db.delete.assert_awaited_once_with(entry)


# --- mail potwierdzający e-mail ---


async def test_verification_mail_is_sent(db, targets) -> None:
    user = make_user(UserRole.CANDIDATE, "hash", email_verified_at=None)
    entry = _queue(db, OutboxKind.EMAIL_VERIFICATION, user)

    await process_next(targets)

    assert "/verify-email#token=" in targets.mail.send.await_args.kwargs["text"]
    db.delete.assert_awaited_once_with(entry)


async def test_no_verification_mail_for_verified_user(db, targets) -> None:
    entry = _queue(db, OutboxKind.EMAIL_VERIFICATION, make_user(UserRole.CANDIDATE, "hash"))

    await process_next(targets)

    targets.mail.send.assert_not_awaited()
    db.delete.assert_awaited_once_with(entry)


# --- ponawianie ---


@pytest.mark.parametrize(
    "error",
    [AIServiceError("connection refused"), StorageError("down"), RuntimeError("nieprzewidziany")],
)
async def test_failed_entry_is_kept_for_later(db, targets, error) -> None:
    entry = _queue(db, OutboxKind.CV_FILE, None)
    targets.storage.delete.side_effect = error
    before = datetime.now(UTC)

    assert await process_next(targets) is True

    db.delete.assert_not_awaited()
    assert entry.attempts == 1
    assert entry.last_error == repr(error)
    assert entry.available_at >= before + timedelta(seconds=OUTBOX_RETRY_BASE_SECONDS)


async def test_hanging_request_times_out(db, targets, monkeypatch) -> None:
    monkeypatch.setattr(outbox_worker, "OUTBOX_SEND_TIMEOUT_SECONDS", 0.01)
    entry = _queue(db, OutboxKind.OFFER, None)

    async def hang(*_) -> None:
        await asyncio.sleep(60)

    targets.ai.delete_offer.side_effect = hang

    assert await process_next(targets) is True
    assert entry.attempts == 1


async def test_retry_delay_is_capped_and_logged_as_error(db, targets, caplog) -> None:
    entry = _queue(db, OutboxKind.OFFER, None, attempts=OUTBOX_ALERT_ATTEMPTS + 1000)
    targets.ai.delete_offer.side_effect = AIServiceError("down")

    await process_next(targets)

    limit = datetime.now(UTC) + timedelta(seconds=OUTBOX_RETRY_MAX_SECONDS)
    assert limit - timedelta(seconds=5) < entry.available_at <= limit
    assert caplog.records[-1].levelname == "ERROR"


async def test_database_error_is_not_recorded_on_entry(db, targets) -> None:
    """Transakcja jest wtedy zepsuta, więc wpisu nie da się zmienić: zostaje, jaki był."""
    entry = _queue(db, OutboxKind.OFFER)
    db.get.side_effect = OperationalError("SELECT", {}, Exception("connection lost"))

    with pytest.raises(OperationalError):
        await process_next(targets)

    assert entry.attempts == 0


async def test_nothing_to_do_when_queue_empty(db, targets) -> None:
    db.scalar = AsyncMock(side_effect=[True, None])
    assert await process_next(targets) is False


async def test_other_sender_holding_lock_is_respected(db, targets) -> None:
    db.scalar = AsyncMock(side_effect=[False])
    assert await process_next(targets) is False
    db.scalar.assert_awaited_once()


async def test_loop_survives_errors(targets, monkeypatch) -> None:
    calls = AsyncMock(
        side_effect=[OperationalError("x", {}, Exception()), True, asyncio.CancelledError()]
    )
    monkeypatch.setattr(outbox_worker, "process_next", calls)
    monkeypatch.setattr(outbox_worker, "OUTBOX_POLL_SECONDS", 0)

    with pytest.raises(asyncio.CancelledError):
        await run_outbox(targets)

    assert calls.await_count == 3


# --- dopasowanie aplikacji ---


def _application(**overrides) -> ApplicationEntity:
    fields = {"id": uuid4(), "offer_id": uuid4(), "candidate_id": uuid4(), "cv_file_id": uuid4()}
    return ApplicationEntity(**(fields | overrides))


async def test_application_gets_match_with_details(db, targets) -> None:
    application, company_id = _application(), uuid4()
    entry = _queue(db, OutboxKind.APPLICATION_MATCH, application, scalars=(company_id,))
    targets.ai.score_cv.return_value = MATCH

    assert await process_next(targets) is True

    targets.ai.score_cv.assert_awaited_once_with(
        company_id, application.offer_id, application.candidate_id, application.cv_file_id
    )
    assert application.match_score == MATCH["final_score"]
    assert application.match_details == MATCH
    db.delete.assert_awaited_once_with(entry)


@pytest.mark.parametrize("application", [None, _application(match_score=0.5)])
async def test_deleted_or_scored_application_is_skipped(db, targets, application) -> None:
    entry = _queue(db, OutboxKind.APPLICATION_MATCH, application)

    await process_next(targets)

    targets.ai.score_cv.assert_not_awaited()
    db.delete.assert_awaited_once_with(entry)


@pytest.mark.parametrize(
    "error", [AIServiceError("down"), AIServiceResponseError(404, "File not found!")]
)
async def test_application_match_is_retried(db, targets, error) -> None:
    application = _application()
    entry = _queue(db, OutboxKind.APPLICATION_MATCH, application, scalars=(uuid4(),))
    targets.ai.score_cv.side_effect = error

    await process_next(targets)

    assert entry.attempts == 1
    assert application.match_score is None
    db.delete.assert_not_awaited()


async def test_cv_without_skills_is_not_retried(db, targets) -> None:
    application = _application()
    entry = _queue(db, OutboxKind.APPLICATION_MATCH, application, scalars=(uuid4(),))
    targets.ai.score_cv.side_effect = AIServiceResponseError(422, "CV has no skills!")

    await process_next(targets)

    assert application.match_score is None
    db.delete.assert_awaited_once_with(entry)


async def test_account_exists_mail_is_sent_without_token(db, targets) -> None:
    entry = _queue(db, OutboxKind.ACCOUNT_EXISTS_EMAIL, make_user(UserRole.CANDIDATE, "hash"))

    await process_next(targets)

    message = targets.mail.send.await_args.kwargs
    assert message["to"] == "jan@example.com"
    assert "token" not in message["text"] + message["html"]
    db.delete.assert_awaited_once_with(entry)


@pytest.mark.parametrize(
    ("status", "reason", "expected"),
    [("approved", None, "została zatwierdzona"), ("rejected", "Zły <NIP>", "Powód: Zły <NIP>")],
)
async def test_company_decision_mail(db, targets, status, reason, expected) -> None:
    company = CompanyEntity(
        name="Firma", approval_status=CompanyApprovalStatus(status), rejection_reason=reason
    )
    user = make_user(UserRole.EMPLOYER, "hash")
    _queue(db, OutboxKind.COMPANY_DECISION_EMAIL, user, scalars=(company,))

    await process_next(targets)

    message = targets.mail.send.await_args.kwargs
    assert message["to"] == user.email
    assert expected in message["text"]
    assert "<NIP>" not in message["html"]


async def test_no_decision_mail_when_company_is_pending_again(db, targets) -> None:
    """Pracodawca zdążył poprawić dane, zanim mail o odrzuceniu wyszedł."""
    company = CompanyEntity(name="Firma", approval_status=CompanyApprovalStatus.PENDING)
    entry = _queue(
        db,
        OutboxKind.COMPANY_DECISION_EMAIL,
        make_user(UserRole.EMPLOYER, "hash"),
        scalars=(company,),
    )

    await process_next(targets)

    targets.mail.send.assert_not_awaited()
    db.delete.assert_awaited_once_with(entry)
