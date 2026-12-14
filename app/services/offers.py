"""Dodawanie ofert pracy w dwóch krokach, razem z modułem AI.

1. ``process_offer``: tytuł i opis idą do modułu AI, który zwraca szkic atrybutów
   (kategorie, skille wymagane i opcjonalne, doświadczenie). Pozostałe dane oferty
   (widełki, miasto, umowa, ``expires_at``...) czekają w szkicu w Redisie
   (``offer_upload:{offer_uuid}``, ważny ``OFFER_DRAFT_TTL_SECONDS``).
2. ``save_offer``: zatwierdzone atrybuty idą do modułu AI, a w bazie powstaje
   wiersz ``job_offers`` z tym samym ``id`` co ``offer_uuid`` w module AI.
"""

import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.ai_module import AIModuleClient, AIServiceError, AIServiceResponseError
from app.models.domain import CompanyEntity, JobOfferEntity, JobOfferStatus, WorkMode
from app.models.schemas import (
    JobOfferCreateRequest,
    JobOfferDetailsResponse,
    JobOfferResponse,
    JobOfferUpdateRequest,
    OfferDraftResponse,
    OfferExtendRequest,
    OfferSaveRequest,
    check_active_from,
    check_publication_end,
)
from app.resources.constants import (
    OFFER_DRAFT_TTL_SECONDS,
    OFFER_MAX_DURATION_DAYS,
    OFFER_REOPEN_WINDOW_DAYS,
)
from app.services.ai_errors import ai_errors

logger = logging.getLogger(__name__)


def _draft_key(offer_uuid: UUID) -> str:
    return f"offer_upload:{offer_uuid}"


async def process_offer(
    company: CompanyEntity,
    body: JobOfferCreateRequest,
    ai_module_client: AIModuleClient,
    redis: Redis,
) -> OfferDraftResponse:
    """Wysyła treść oferty do modułu AI i zapisuje szkic z resztą danych do ``save_offer``.

    Raises:
        HTTPException: kody z modułu AI (np. 422 przy niedozwolonej treści),
            502/503 przy błędzie modułu AI, 503, gdy Redis jest niedostępny.
    """
    offer_uuid = uuid4()

    with ai_errors("Offer"):
        draft = await ai_module_client.process_offer(
            company.id, offer_uuid, body.title, body.description
        )

    try:
        await redis.set(
            _draft_key(offer_uuid),
            json.dumps({"company_id": str(company.id), "offer": body.model_dump(mode="json")}),
            ex=OFFER_DRAFT_TTL_SECONDS,
        )
    except RedisError:
        logger.exception("Redis unavailable, offer draft not saved")
        raise HTTPException(503, "Service temporarily unavailable, try again later!")

    return OfferDraftResponse(
        offer_uuid=offer_uuid,
        title=body.title,
        job_categories=draft.get("job_categories") or [],
        skills_required=draft.get("skills_required") or [],
        skills_optional=draft.get("skills_optional") or [],
        experience=draft.get("experience"),
    )


async def _load_draft(redis: Redis, company: CompanyEntity, offer_uuid: UUID) -> dict:
    """Zwraca szkic oferty firmy z Redisa.

    Szkic innej firmy jest traktowany jak nieistniejący.

    Raises:
        HTTPException: 404, gdy szkicu nie ma, wygasł albo należy do innej firmy,
            503, gdy Redis jest niedostępny.
    """
    try:
        raw = await redis.get(_draft_key(offer_uuid))
    except RedisError:
        logger.exception("Redis unavailable, offer draft not read")
        raise HTTPException(503, "Service temporarily unavailable, try again later!")

    draft = json.loads(raw) if raw is not None else None
    if draft is None or draft["company_id"] != str(company.id):
        raise HTTPException(404, "Offer draft not found or expired!")
    return draft


def offer_details(offer: JobOfferEntity) -> dict[str, Any]:
    """Kopia pól oferty dla wyszukiwarki modułu AI (``details`` w ``/offers/save``
    i ``PUT /offers/details``), w postaci gotowej do JSON.

    Kwoty mają zawsze dwa miejsca po przecinku, żeby ``1000`` i ``1000.00`` dawały
    ten sam napis (porównanie przed i po edycji).
    """
    return {
        "work_mode": str(offer.work_mode),
        "city": offer.city,
        "contract_type": str(offer.contract_type),
        "salary_min": f"{offer.salary_min:.2f}",
        "salary_max": f"{offer.salary_max:.2f}",
        "salary_period": str(offer.salary_period),
        "salary_currency": offer.salary_currency,
    }


async def save_offer(
    db: AsyncSession,
    company: CompanyEntity,
    body: OfferSaveRequest,
    ai_module_client: AIModuleClient,
    redis: Redis,
) -> JobOfferEntity:
    """Zatwierdza atrybuty szkicu w module AI i zapisuje ofertę w bazie jako aktywną.

    Moduł AI zapisuje ofertę od razu jako aktywną, więc w bazie też ma status ``active``;
    kandydaci widzą ją dopiero od ``active_from``.
    Dane ze szkicu są walidowane ponownie, bo ``expires_at`` mogło w międzyczasie minąć.
    Wiersz jest zapisywany (``flush``) przed wywołaniem modułu AI, żeby drugi zapis
    tego samego szkicu zatrzymał się na kluczu głównym, zanim oferta trafi do modułu AI.
    Gdy moduł AI odrzuci atrybuty, transakcja jest wycofywana. Gdy po akceptacji nie
    uda się commit, oferta jest usuwana z modułu AI, żeby oba miejsca się zgadzały.

    Raises:
        HTTPException: 404, gdy brak szkicu, 409, gdy ta oferta jest już zapisana,
            422, gdy dane szkicu przestały być poprawne, kody z modułu AI (np. 422
            przy niepoprawnych atrybutach), 502/503 przy błędzie modułu AI,
            503, gdy Redis jest niedostępny.
    """
    draft = await _load_draft(redis, company, body.offer_uuid)

    try:
        data = JobOfferCreateRequest.model_validate(draft["offer"])
    except ValidationError as e:
        messages = "; ".join(error["msg"] for error in e.errors())
        raise HTTPException(422, f"Offer draft is no longer valid: {messages}")

    offer = JobOfferEntity(
        id=body.offer_uuid,
        company_id=company.id,
        status=JobOfferStatus.ACTIVE,
        # Bez daty w żądaniu publikacja zaczyna się w chwili zapisu, a nie /process.
        active_from=data.active_from or datetime.now(UTC),
        **data.model_dump(exclude={"active_from"}),
    )
    db.add(offer)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "This offer is already saved!")

    try:
        with ai_errors("Offer"):
            await ai_module_client.save_offer(
                company.id,
                body.offer_uuid,
                body.job_categories,
                body.skills_required,
                body.skills_optional,
                body.experience,
                offer.active_from,
                offer.expires_at,
                offer_details(offer),
            )
    except HTTPException:
        await db.rollback()
        raise

    try:
        await db.commit()
    except SQLAlchemyError:
        await db.rollback()
        logger.exception("Offer %s accepted by AI service but not saved in database", offer.id)
        await _delete_from_ai(ai_module_client, company.id, body.offer_uuid)
        raise
    await db.refresh(offer)

    try:
        await redis.delete(_draft_key(body.offer_uuid))
    except RedisError:
        # Szkic i tak wygaśnie, a ponowny /save zatrzyma się na kluczu głównym (409).
        logger.warning("Redis unavailable, offer draft %s not deleted", body.offer_uuid)

    return offer


async def _delete_from_ai(
    ai_module_client: AIModuleClient, company_id: UUID, offer_uuid: UUID
) -> None:
    """Usuwa ofertę z modułu AI po nieudanym zapisie w bazie; błąd jest tylko logowany.

    Moduł AI zapisuje ofertę w tle, więc tuż po ``/save`` może jej jeszcze nie mieć (404).
    """
    try:
        await ai_module_client.delete_offer(company_id, offer_uuid)
    except AIServiceError:
        logger.exception(
            "Could not delete offer %s from AI service, data is out of sync", offer_uuid
        )


async def delete_offer(
    db: AsyncSession,
    company: CompanyEntity,
    offer_id: UUID,
    ai_module_client: AIModuleClient,
) -> None:
    """Usuwa ofertę firmy z bazy (z aplikacjami na nią) i z modułu AI (z dopasowaniami).

    Kolejność jak przy zapisie: ``DELETE`` w bazie (bez commita), potem moduł AI,
    a na końcu commit. Gdy moduł AI nie działa, transakcja jest wycofywana i oferta
    zostaje. Brak oferty w module AI (404) nie jest błędem: nie ma tam czego usuwać.

    Raises:
        HTTPException: 404, gdy firma nie ma takiej oferty, 502/503, gdy moduł AI
            nie działa.
    """
    result = await db.execute(
        delete(JobOfferEntity)
        .where(JobOfferEntity.id == offer_id, JobOfferEntity.company_id == company.id)
        .returning(JobOfferEntity.id)
    )
    if result.scalar_one_or_none() is None:
        await db.rollback()
        raise HTTPException(404, "Offer not found!")

    try:
        with ai_errors("Offer"):
            try:
                await ai_module_client.delete_offer(company.id, offer_id)
            except AIServiceResponseError as e:
                if e.status_code != 404:
                    raise
                logger.warning("Offer %s not found in AI service, deleting only locally", offer_id)
    except HTTPException:
        await db.rollback()
        raise

    try:
        await db.commit()
    except SQLAlchemyError:
        await db.rollback()
        logger.exception("Offer %s deleted from AI service but not from database", offer_id)
        raise


async def _get_offer(db: AsyncSession, company: CompanyEntity, offer_id: UUID) -> JobOfferEntity:
    """Zwraca ofertę firmy.

    Raises:
        HTTPException: 404, gdy firma nie ma takiej oferty.
    """
    offer = await db.scalar(
        select(JobOfferEntity).where(
            JobOfferEntity.id == offer_id, JobOfferEntity.company_id == company.id
        )
    )
    if offer is None:
        raise HTTPException(404, "Offer not found!")
    return offer


# Atrybuty oferty trzymane tylko w module AI (nie ma ich w ``job_offers`` backendu).
_AI_ONLY_FIELDS = ("job_categories", "skills_required", "skills_optional", "experience")
# Pola wysyłane do modułu AI przy zmianie; tytuł i opis są w obu miejscach.
_AI_FIELDS = ("title", "description", *_AI_ONLY_FIELDS)


def _details_response(offer: JobOfferEntity, attributes: dict) -> JobOfferDetailsResponse:
    base = JobOfferResponse.model_validate(offer).model_dump()
    return JobOfferDetailsResponse(
        **base,
        job_categories=attributes.get("job_categories") or [],
        skills_required=attributes.get("skills_required") or [],
        skills_optional=attributes.get("skills_optional") or [],
        experience=attributes.get("experience"),
    )


async def get_offer_details(
    db: AsyncSession,
    company: CompanyEntity,
    offer_id: UUID,
    ai_module_client: AIModuleClient,
) -> JobOfferDetailsResponse:
    """Zwraca ofertę firmy z bazy razem z jej atrybutami z modułu AI.

    Raises:
        HTTPException: 404, gdy firma nie ma takiej oferty, 409, gdy moduł AI jeszcze
            jej nie zapisał, 502/503, gdy moduł AI nie działa.
    """
    offer = await _get_offer(db, company, offer_id)
    with ai_errors("Offer", missing_is_pending=True):
        attributes = await ai_module_client.get_offer_attributes(company.id, offer.id)
    return _details_response(offer, attributes)


async def update_offer(
    db: AsyncSession,
    company: CompanyEntity,
    offer_id: UUID,
    body: JobOfferUpdateRequest,
    ai_module_client: AIModuleClient,
) -> JobOfferDetailsResponse:
    """Zmienia ofertę firmy w bazie i, jeśli zmienia się treść albo atrybuty, w module AI.

    Spójność (``salary_min <= salary_max``, miasto dla pracy niezdalnej) jest
    sprawdzana na ofercie po zmianie. ``active_from`` można przesunąć tylko przed
    startem publikacji. Kolejność jak przy zamykaniu: zmiany w bazie (bez commita),
    moduł AI, commit. W module AI najpierw zmiany, które da się cofnąć (okres
    publikacji, kopia pól do wyszukiwarki, tylko gdy się zmieniły), a na końcu treść
    i atrybuty. Gdy moduł AI odrzuci zmiany, nie działa albo nie uda się commit,
    baza jest wycofywana, a wcześniejsze kroki w module AI cofane. Przy zmianie treści
    albo atrybutów moduł AI liczy dopasowania od nowa.

    Raises:
        HTTPException: 404, gdy firma nie ma takiej oferty, 409, gdy moduł AI jeszcze
            jej nie zapisał albo oferta już wystartowała, a zmienia się ``active_from``,
            422 przy niespójnych danych albo zmianach odrzuconych przez moduł AI,
            502/503, gdy moduł AI nie działa.
    """
    offer = await _get_offer(db, company, offer_id)
    changes = body.model_dump(exclude_unset=True)
    old_active_from = offer.active_from
    old_details = offer_details(offer)

    if "active_from" in changes:
        now = datetime.now(UTC)
        if old_active_from <= now:
            raise HTTPException(409, "Offer is already published, active_from cannot be changed!")
        try:
            check_active_from(changes["active_from"], now)
            check_publication_end(offer.expires_at, max(now, changes["active_from"]))
        except ValueError as e:
            raise HTTPException(422, f"{e}; change expires_at first with /extend if needed")

    for field, value in changes.items():
        if field not in _AI_ONLY_FIELDS:
            setattr(offer, field, value)

    if offer.salary_min > offer.salary_max:
        await db.rollback()
        raise HTTPException(422, "salary_min cannot be greater than salary_max!")
    if offer.city is None and offer.work_mode != WorkMode.REMOTE:
        await db.rollback()
        raise HTTPException(422, "city is required unless work_mode is remote!")

    ai_changes = {field: value for field, value in changes.items() if field in _AI_FIELDS}
    new_details = offer_details(offer)
    # Zmiany w module AI, które da się cofnąć, w kolejności wykonania.
    undo: list[tuple[str, Callable[[], Awaitable[None]]]] = []
    try:
        with ai_errors("Offer", missing_is_pending=True):
            if "active_from" in changes:
                await ai_module_client.set_offer_period(
                    company.id, offer.id, active_from=changes["active_from"]
                )
                undo.append(
                    (
                        "active_from",
                        lambda: ai_module_client.set_offer_period(
                            company.id, offer_id, active_from=old_active_from
                        ),
                    )
                )
            if new_details != old_details:
                await ai_module_client.set_offer_details(company.id, offer.id, new_details)
                undo.append(
                    (
                        "details",
                        lambda: ai_module_client.set_offer_details(
                            company.id, offer_id, old_details
                        ),
                    )
                )
            # Atrybutów nie da się cofnąć, więc idą na końcu: gdy się nie uda,
            # wcześniejsze kroki są cofane, a gdy się uda, zostaje tylko commit.
            if ai_changes:
                attributes = await ai_module_client.update_offer_attributes(
                    company.id, offer.id, ai_changes
                )
            else:
                attributes = await ai_module_client.get_offer_attributes(company.id, offer.id)
    except HTTPException:
        await db.rollback()
        await _undo_in_ai(offer_id, undo)
        raise

    await _commit_or_undo(db, offer_id, undo)
    await db.refresh(offer)
    return _details_response(offer, attributes)


async def _commit_or_undo(
    db: AsyncSession, offer_id: UUID, undo: list[tuple[str, Callable[[], Awaitable[None]]]]
) -> None:
    """Zatwierdza transakcję; gdy commit się nie uda, wycofuje ją i cofa zmiany w module AI.

    Raises:
        SQLAlchemyError: błąd commita, po wycofaniu i próbie cofnięcia zmian w module AI.
    """
    try:
        await db.commit()
    except SQLAlchemyError:
        await db.rollback()
        logger.exception("Offer %s changed in AI service but not in database", offer_id)
        await _undo_in_ai(offer_id, undo)
        raise


async def _undo_in_ai(
    offer_id: UUID, undo: list[tuple[str, Callable[[], Awaitable[None]]]]
) -> None:
    """Cofa w module AI zmiany z nieudanej edycji (od ostatniej); błędy są tylko logowane."""
    for name, action in reversed(undo):
        try:
            await action()
        except AIServiceError:
            logger.exception(
                "Could not restore %s of offer %s in AI service, data is out of sync",
                name,
                offer_id,
            )


async def extend_offer(
    db: AsyncSession,
    company: CompanyEntity,
    offer_id: UUID,
    body: OfferExtendRequest,
    ai_module_client: AIModuleClient,
) -> JobOfferEntity:
    """Przedłuża ofertę albo wznawia wygasłą, ustawiając nowe ``expires_at`` (też w module AI).

    Reguły:

    - zamkniętej ręcznie oferty nie da się przedłużyć (409),
    - wygasłą można wznowić najwyżej ``OFFER_REOPEN_WINDOW_DAYS`` dni po
      wygaśnięciu (409); starszą trzeba dodać od nowa,
    - nowe ``expires_at`` musi być późniejsze niż obecne i niż teraz, a najwyżej
      ``OFFER_MAX_DURATION_DAYS`` dni od początku publikacji albo od teraz, gdy
      oferta już wystartowała (422).

    Kolejność jak przy zamykaniu: zmiana w bazie (bez commita), moduł AI, commit.
    Gdy moduł AI nie przyjmie zmiany, baza jest wycofywana; gdy przyjmie, a nie uda się
    commit, w module AI przywracane jest poprzednie ``expires_at``. Brak oferty
    w module AI (404) nie jest błędem.

    Raises:
        HTTPException: 404, gdy firma nie ma takiej oferty, 409 albo 422 jak wyżej,
            502/503, gdy moduł AI nie działa (wtedy data się nie zmienia).
    """
    offer = await _get_offer(db, company, offer_id)
    now = datetime.now(UTC)

    if offer.status == JobOfferStatus.CLOSED:
        raise HTTPException(409, "Closed offer cannot be extended!")
    if offer.expires_at < now - timedelta(days=OFFER_REOPEN_WINDOW_DAYS):
        raise HTTPException(
            409,
            f"Offer expired more than {OFFER_REOPEN_WINDOW_DAYS} days ago, create a new one!",
        )
    if body.expires_at <= max(offer.expires_at, now):
        raise HTTPException(422, "expires_at must be later than the current one and than now!")
    if body.expires_at > max(now, offer.active_from) + timedelta(days=OFFER_MAX_DURATION_DAYS):
        raise HTTPException(
            422,
            f"expires_at cannot be more than {OFFER_MAX_DURATION_DAYS} days after active_from!",
        )

    old_expires_at = offer.expires_at
    offer.expires_at = body.expires_at

    undo: list[tuple[str, Callable[[], Awaitable[None]]]] = []
    try:
        with ai_errors("Offer"):
            try:
                await ai_module_client.set_offer_period(
                    company.id, offer_id, expires_at=body.expires_at
                )
                undo.append(
                    (
                        "expires_at",
                        lambda: ai_module_client.set_offer_period(
                            company.id, offer_id, expires_at=old_expires_at
                        ),
                    )
                )
            except AIServiceResponseError as e:
                if e.status_code != 404:
                    raise
                logger.warning("Offer %s not found in AI service, extending only locally", offer_id)
    except HTTPException:
        await db.rollback()
        raise

    await _commit_or_undo(db, offer_id, undo)
    await db.refresh(offer)
    return offer


async def close_offer(
    db: AsyncSession,
    company: CompanyEntity,
    offer_id: UUID,
    ai_module_client: AIModuleClient,
) -> JobOfferEntity:
    """Zamyka ofertę firmy przed ``expires_at`` (status ``closed``) i dezaktywuje ją w module AI.

    Kolejność jak przy usuwaniu: zmiana w bazie (bez commita), moduł AI, commit.
    Gdy moduł AI nie działa, oferta zostaje otwarta; gdy ją dezaktywował, a nie uda się
    commit, jest w nim aktywowana z powrotem. Brak oferty w module AI (404) nie jest
    błędem. Zamknięcie już zamkniętej oferty niczego nie zmienia.

    Raises:
        HTTPException: 404, gdy firma nie ma takiej oferty, 502/503, gdy moduł AI
            nie działa.
    """
    offer = await _get_offer(db, company, offer_id)
    if offer.status == JobOfferStatus.CLOSED:
        return offer

    offer.status = JobOfferStatus.CLOSED

    undo: list[tuple[str, Callable[[], Awaitable[None]]]] = []
    try:
        with ai_errors("Offer"):
            try:
                await ai_module_client.set_offer_inactive(company.id, offer_id)
                undo.append(
                    (
                        "active_status",
                        lambda: ai_module_client.set_offer_active(company.id, offer_id),
                    )
                )
            except AIServiceResponseError as e:
                if e.status_code != 404:
                    raise
                logger.warning("Offer %s not found in AI service, closing only locally", offer_id)
    except HTTPException:
        await db.rollback()
        raise

    await _commit_or_undo(db, offer_id, undo)
    await db.refresh(offer)
    return offer


async def delete_all_from_ai_module(ai_module_client: AIModuleClient, company_id: UUID) -> None:
    """Usuwa wszystkie oferty firmy z modułu AI (z dopasowaniami), np. przed usunięciem konta.

    Raises:
        HTTPException: 503, gdy moduł AI jest niedostępny, 502 przy jego błędzie.
    """
    with ai_errors("Offer"):
        await ai_module_client.delete_all_offers(company_id)
