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
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_module_client import AIModuleClient, AIServiceError, AIServiceResponseError
from app.models.domain import CompanyEntity, JobOfferEntity, JobOfferStatus
from app.models.schemas import JobOfferCreateRequest, OfferDraftResponse, OfferSaveRequest
from app.resources.constants import OFFER_DRAFT_TTL_SECONDS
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


async def close_offer(
    db: AsyncSession,
    company: CompanyEntity,
    offer_id: UUID,
    ai_module_client: AIModuleClient,
) -> JobOfferEntity:
    """Zamyka ofertę firmy przed ``expires_at`` (status ``closed``) i dezaktywuje ją w module AI.

    Kolejność jak przy usuwaniu: zmiana w bazie (bez commita), moduł AI, commit.
    Gdy moduł AI nie działa, oferta zostaje otwarta. Brak oferty w module AI (404)
    nie jest błędem. Zamknięcie już zamkniętej oferty niczego nie zmienia.

    Raises:
        HTTPException: 404, gdy firma nie ma takiej oferty, 502/503, gdy moduł AI
            nie działa.
    """
    offer = await db.scalar(
        select(JobOfferEntity).where(
            JobOfferEntity.id == offer_id, JobOfferEntity.company_id == company.id
        )
    )
    if offer is None:
        raise HTTPException(404, "Offer not found!")
    if offer.status == JobOfferStatus.CLOSED:
        return offer

    offer.status = JobOfferStatus.CLOSED

    try:
        with ai_errors("Offer"):
            try:
                await ai_module_client.set_offer_inactive(company.id, offer_id)
            except AIServiceResponseError as e:
                if e.status_code != 404:
                    raise
                logger.warning("Offer %s not found in AI service, closing only locally", offer_id)
    except HTTPException:
        await db.rollback()
        raise

    await db.commit()
    await db.refresh(offer)
    return offer


async def delete_all_from_ai_module(ai_module_client: AIModuleClient, company_id: UUID) -> None:
    """Usuwa wszystkie oferty firmy z modułu AI (z dopasowaniami), np. przed usunięciem konta.

    Raises:
        HTTPException: 503, gdy moduł AI jest niedostępny, 502 przy jego błędzie.
    """
    with ai_errors("Offer"):
        await ai_module_client.delete_all_offers(company_id)
