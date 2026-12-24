"""Pętla w tle, która wysyła wpisy z outboxa do modułu AI i magazynu plików oraz maile.

Działa w procesie API (uruchamiana w ``lifespan``). Przy kilku procesach każdy ma swoją
pętlę, ale blokada w Postgresie dopuszcza jednego nadawcę naraz. Wpis znika dopiero po
udanej wysyłce, więc po awarii może zostać wysłany drugi raz; wszystkie operacje
to znoszą. Zob. ``app.services.outbox``.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.ai_module import AIModuleClient, AIServiceResponseError
from app.clients.mail import MailClient
from app.clients.storage import Storage
from app.database import AsyncSessionLocal
from app.models.domain import (
    ApplicationEntity,
    CompanyApprovalStatus,
    CompanyEntity,
    CVFileEntity,
    JobOfferEntity,
    JobOfferStatus,
    OutboxEntity,
    OutboxKind,
    UserEntity,
)
from app.models.schemas import ApplicationMatch
from app.resources.constants import (
    COMPANY_DECISION_MAIL_HOURS,
    EMAIL_VERIFICATION_TOKEN_HOURS,
    OUTBOX_ALERT_ATTEMPTS,
    OUTBOX_POLL_SECONDS,
    OUTBOX_RETRY_BASE_SECONDS,
    OUTBOX_RETRY_MAX_SECONDS,
    OUTBOX_SEND_TIMEOUT_SECONDS,
    PASSWORD_RESET_TOKEN_MINUTES,
)
from app.services.companies import public_company_ids
from app.services.cvs import cv_storage_path, cv_storage_prefix
from app.services.employer_offers import offer_details
from app.services.mails import (
    account_exists_mail,
    company_decision_mail,
    email_verification_mail,
    password_reset_mail,
)
from app.services.outbox import MAIL_KINDS

logger = logging.getLogger(__name__)

# Dowolna stała: klucz blokady Postgresa, którą trzyma aktualny nadawca.
_SENDER_LOCK = 7_203_411


@dataclass(frozen=True)
class OutboxTargets:
    """Systemy, do których wysyła outbox."""

    ai: AIModuleClient
    storage: Storage
    mail: MailClient


def _send_timeout() -> asyncio.Timeout:
    """Limit czasu na wysyłkę.

    Nie obejmować nim zapytań do bazy: przerwane zapytanie psuje transakcję,
    w której zapisywany jest wynik próby.
    """
    return asyncio.timeout(OUTBOX_SEND_TIMEOUT_SECONDS)


async def _ignore_missing(request: Awaitable[None]) -> None:
    """Przy usuwaniu 404 z modułu AI znaczy, że nie ma już czego usuwać."""
    try:
        await request
    except AIServiceResponseError as e:
        if e.status_code != 404:
            raise


async def _sync_offer(db: AsyncSession, targets: OutboxTargets, entry: OutboxEntity) -> None:
    """Ustawia w module AI status, okres publikacji, kopię pól i treść oferty z bazy.

    Oferty, której nie ma w bazie, nie może być też w module AI. 404 dla istniejącej
    oferty jest błędem do ponowienia: moduł AI zapisuje oferty w tle i tuż po ``/save``
    może jej jeszcze nie mieć.
    """
    ai, company_id, offer_id = targets.ai, entry.owner_id, entry.entity_id
    offer = await db.get(JobOfferEntity, offer_id)
    # Zamkniętej oferty, a także oferty firmy zablokowanej albo niezatwierdzonej, nie ma
    # w wyszukiwarce i dopasowaniach.
    published = (
        offer is not None
        and offer.status != JobOfferStatus.CLOSED
        and await db.scalar(public_company_ids().where(CompanyEntity.id == company_id)) is not None
    )

    async with _send_timeout():
        if offer is None:
            await _ignore_missing(ai.delete_offer(company_id, offer_id))
            return

        # Najpierw status: dla nieaktywnej oferty moduł AI nie liczy dopasowań po zmianie
        # okresu.
        if not published:
            await ai.set_offer_inactive(company_id, offer_id)
        await ai.set_offer_period(
            company_id, offer_id, active_from=offer.active_from, expires_at=offer.expires_at
        )
        await ai.set_offer_details(company_id, offer_id, offer_details(offer))
        if published:
            # Przywraca ofertę po odblokowaniu właściciela albo zatwierdzeniu firmy.
            await ai.set_offer_active(company_id, offer_id)

        # Treść różni się tylko po nieudanym commicie edycji. Bez porównania każda
        # synchronizacja kasowałaby dopasowania i liczyła je od nowa.
        current = await ai.get_offer_attributes(company_id, offer_id)
        text = {"title": offer.title, "description": offer.description}
        changes = {field: value for field, value in text.items() if current.get(field) != value}
        if changes:
            logger.warning("Offer %s text differs in AI service, restoring", offer_id)
            await ai.update_offer_attributes(company_id, offer_id, changes)


async def _sync_cv(db: AsyncSession, targets: OutboxTargets, entry: OutboxEntity) -> None:
    """Usuwa z modułu AI CV, którego nie ma w bazie, i wyrównuje, które CV jest aktywne.

    Aktywność trzeba przywracać, bo moduł AI po przyjęciu nowego CV dezaktywuje
    poprzednie, także gdy zapis nowego w bazie się nie udał. Zablokowany kandydat nie ma
    w module AI aktywnego CV, więc pracodawcy nie widzą go w dopasowaniach.
    """
    ai, user_id, cv_id = targets.ai, entry.owner_id, entry.entity_id
    cv = await db.get(CVFileEntity, cv_id)
    active_id = await db.scalar(
        select(CVFileEntity.id).where(
            CVFileEntity.candidate_id == user_id, CVFileEntity.is_active.is_(True)
        )
    )
    blocked = active_id is not None and await db.scalar(
        select(UserEntity.is_blocked).where(UserEntity.id == user_id)
    )

    async with _send_timeout():
        if cv is None:
            await _ignore_missing(ai.delete_cv(user_id, cv_id))
        elif not cv.is_active:
            await ai.set_cv_inactive(user_id, cv_id)
        if active_id is not None and blocked:
            await ai.set_cv_inactive(user_id, active_id)
        elif active_id is not None:
            await ai.set_cv_active(user_id, active_id)


async def _sync_cv_file(db: AsyncSession, targets: OutboxTargets, entry: OutboxEntity) -> None:
    """Usuwa z magazynu plik CV, którego nie ma w bazie (usunięte albo porzucony szkic)."""
    if await db.get(CVFileEntity, entry.entity_id) is not None:
        return
    async with _send_timeout():
        await targets.storage.delete(cv_storage_path(entry.owner_id, entry.entity_id))


async def _sync_company(db: AsyncSession, targets: OutboxTargets, entry: OutboxEntity) -> None:
    """Usuwa z modułu AI wszystkie oferty firmy, której nie ma w bazie."""
    if await db.get(CompanyEntity, entry.entity_id) is not None:
        return
    async with _send_timeout():
        await targets.ai.delete_all_offers(entry.entity_id)


async def _sync_candidate(db: AsyncSession, targets: OutboxTargets, entry: OutboxEntity) -> None:
    """Usuwa z modułu AI i magazynu wszystkie CV kandydata, którego nie ma w bazie."""
    if await db.get(UserEntity, entry.entity_id) is not None:
        return
    async with _send_timeout():
        await targets.ai.delete_all_cvs(entry.entity_id)
        # Cały prefiks, więc także pliki z niezatwierdzonych szkiców.
        await targets.storage.delete_prefix(cv_storage_prefix(entry.entity_id))


async def _score_application(db: AsyncSession, targets: OutboxTargets, entry: OutboxEntity) -> None:
    """Zapisuje w aplikacji wynik dopasowania CV do oferty z modułu AI.

    Raz zapisany wynik się nie zmienia, także po edycji CV albo oferty.
    """
    application = await db.get(ApplicationEntity, entry.entity_id)
    if application is None or application.match_score is not None:
        return
    company_id = await db.scalar(
        select(JobOfferEntity.company_id).where(JobOfferEntity.id == application.offer_id)
    )
    if company_id is None:
        return

    try:
        async with _send_timeout():
            result = await targets.ai.score_cv(
                company_id, application.offer_id, application.candidate_id, application.cv_file_id
            )
    except AIServiceResponseError as e:
        if e.status_code != 422:
            raise
        # CV bez skilli: ponawianie nic nie da, aplikacja zostaje bez wyniku.
        logger.warning("Application %s cannot be scored: %s", application.id, e.detail)
        return

    match = ApplicationMatch.model_validate(result)
    application.match_score = match.final_score
    application.match_details = match.model_dump(mode="json")


async def _send_mail(
    targets: OutboxTargets, entry: OutboxEntity, message: dict[str, str], max_age: timedelta
) -> None:
    """Wysyła mail, chyba że wpis czeka już dłużej niż ``max_age``.

    Po długiej awarii poczty albo stałym odrzucaniu adresu rezygnuje: mail, na który
    nikt już nie czeka, tylko by niepokoił.
    """
    if datetime.now(UTC) - entry.created_at > max_age:
        logger.error(
            "Mail %s for user %s not sent: %s", entry.kind, entry.entity_id, entry.last_error
        )
        return
    async with _send_timeout():
        await targets.mail.send(**message)


# W mailach z linkiem token powstaje dopiero przy wysyłce, więc nie leży nigdzie w bazie.


async def _send_password_reset(
    db: AsyncSession, targets: OutboxTargets, entry: OutboxEntity
) -> None:
    """Wysyła link do resetu hasła."""
    user = await db.get(UserEntity, entry.entity_id)
    if user is not None and not user.is_blocked:
        max_age = timedelta(minutes=PASSWORD_RESET_TOKEN_MINUTES)
        await _send_mail(targets, entry, password_reset_mail(user), max_age)


async def _send_email_verification(
    db: AsyncSession, targets: OutboxTargets, entry: OutboxEntity
) -> None:
    """Wysyła link potwierdzający e-mail, jeśli adres nie jest jeszcze potwierdzony."""
    user = await db.get(UserEntity, entry.entity_id)
    if user is not None and not user.is_blocked and user.email_verified_at is None:
        max_age = timedelta(hours=EMAIL_VERIFICATION_TOKEN_HOURS)
        await _send_mail(targets, entry, email_verification_mail(user), max_age)


async def _send_account_exists(
    db: AsyncSession, targets: OutboxTargets, entry: OutboxEntity
) -> None:
    """Informuje właściciela konta o próbie ponownej rejestracji jego adresu."""
    user = await db.get(UserEntity, entry.entity_id)
    if user is not None and not user.is_blocked:
        max_age = timedelta(hours=EMAIL_VERIFICATION_TOKEN_HOURS)
        await _send_mail(targets, entry, account_exists_mail(user), max_age)


async def _send_company_decision(
    db: AsyncSession, targets: OutboxTargets, entry: OutboxEntity
) -> None:
    """Wysyła pracodawcy aktualną decyzję admina w sprawie jego firmy."""
    user = await db.get(UserEntity, entry.entity_id)
    if user is None or user.is_blocked:
        return
    company = await db.scalar(select(CompanyEntity).where(CompanyEntity.owner_user_id == user.id))
    if company is not None and company.approval_status != CompanyApprovalStatus.PENDING:
        max_age = timedelta(hours=COMPANY_DECISION_MAIL_HOURS)
        await _send_mail(targets, entry, company_decision_mail(user, company), max_age)


_HANDLERS: dict[
    OutboxKind, Callable[[AsyncSession, OutboxTargets, OutboxEntity], Awaitable[None]]
] = {
    OutboxKind.OFFER: _sync_offer,
    OutboxKind.CV: _sync_cv,
    OutboxKind.CV_FILE: _sync_cv_file,
    OutboxKind.COMPANY: _sync_company,
    OutboxKind.CANDIDATE: _sync_candidate,
    OutboxKind.PASSWORD_RESET_EMAIL: _send_password_reset,
    OutboxKind.EMAIL_VERIFICATION: _send_email_verification,
    OutboxKind.ACCOUNT_EXISTS_EMAIL: _send_account_exists,
    OutboxKind.COMPANY_DECISION_EMAIL: _send_company_decision,
    OutboxKind.APPLICATION_MATCH: _score_application,
}


def _schedule_retry(entry: OutboxEntity, error: Exception) -> None:
    """Odkłada wpis na później, po każdej nieudanej próbie na dwa razy dłużej."""
    entry.attempts += 1
    entry.last_error = repr(error)
    # Wykładnik ograniczony, żeby po wielu próbach nie liczyć ogromnych potęg.
    delay = OUTBOX_RETRY_BASE_SECONDS * 2 ** min(entry.attempts - 1, 16)
    entry.available_at = datetime.now(UTC) + timedelta(seconds=min(delay, OUTBOX_RETRY_MAX_SECONDS))

    level = logging.ERROR if entry.attempts >= OUTBOX_ALERT_ATTEMPTS else logging.WARNING
    logger.log(
        level,
        "Outbox: %s %s not synchronized (attempt %d): %r",
        entry.kind,
        entry.entity_id,
        entry.attempts,
        error,
    )


async def process_next(targets: OutboxTargets) -> bool:
    """Obsługuje najstarszy gotowy wpis (maile przed resztą): po sukcesie go usuwa, po błędzie odkłada.

    Stan rekordu jest czytany po pobraniu wpisu, więc zmiana zatwierdzona w trakcie
    wysyłki nie ginie: ma własny wpis, obsługiwany później.

    Returns:
        ``True``, gdy wpis został obsłużony (także nieudanie), ``False``, gdy nie ma
        gotowych wpisów albo wysyła już inny proces.

    Raises:
        SQLAlchemyError: Przy błędzie bazy; wpis zostaje wtedy bez zmian.
    """
    async with AsyncSessionLocal() as db, db.begin():
        if not await db.scalar(select(func.pg_try_advisory_xact_lock(_SENDER_LOCK))):
            return False

        entry = await db.scalar(
            select(OutboxEntity)
            .where(OutboxEntity.available_at <= datetime.now(UTC))
            # Maile pierwsze: użytkownik na nie czeka, a zawieszony moduł AI potrafi
            # zająć pętlę na minutę przy każdym wpisie.
            .order_by(OutboxEntity.kind.not_in(MAIL_KINDS), OutboxEntity.id)
            .limit(1)
        )
        if entry is None:
            return False

        try:
            await _HANDLERS[entry.kind](db, targets, entry)
        except SQLAlchemyError:
            raise
        except Exception as e:
            # Każdy inny błąd, także nieprzewidziany: jeden wpis nie może blokować reszty.
            _schedule_retry(entry, e)
        else:
            await db.delete(entry)
        return True


async def run_outbox(targets: OutboxTargets) -> None:
    """Obsługuje wpisy bez końca, aż zadanie zostanie anulowane przy zamykaniu API."""
    while True:
        try:
            worked = await process_next(targets)
        except Exception:
            logger.exception("Outbox worker failed, retrying")
            worked = False
        if not worked:
            await asyncio.sleep(OUTBOX_POLL_SECONDS)
