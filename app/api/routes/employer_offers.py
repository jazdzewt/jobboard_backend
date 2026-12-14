"""Endpointy ofert pracy pracodawcy: przetworzenie treści przez moduł AI, zapis, zamykanie i usuwanie."""

from uuid import UUID

from fastapi import APIRouter, Depends
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_module_client import AIModuleClient
from app.api.validation import validate_text
from app.database import get_db
from app.dependencies import (
    get_ai_module_client,
    get_blacklist_validator,
    get_redis,
    require_role,
)
from app.models.domain import UserEntity, UserRole
from app.models.schemas import (
    JobOfferCreateRequest,
    JobOfferResponse,
    OfferDraftResponse,
    OfferSaveRequest,
)
from app.rate_limit import ai_module_rate_limit
from app.services import offers as offer_service
from app.services.companies import get_own_company
from app.validators.base import InputValidator

router = APIRouter()

_employer = require_role(UserRole.EMPLOYER)


@router.post(
    "/process",
    response_model=OfferDraftResponse,
    dependencies=[Depends(ai_module_rate_limit)],
    summary="Przetworzenie oferty i propozycja atrybutów",
)
async def process_offer(
    body: JobOfferCreateRequest,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
    redis: Redis = Depends(get_redis),
    blacklist_validator: InputValidator = Depends(get_blacklist_validator),
):
    """Sprawdza dane oferty, wysyła jej treść do modułu AI i zwraca szkic atrybutów.

    Pracodawca sprawdza i poprawia atrybuty (kategorie, skille wymagane i opcjonalne,
    doświadczenie), a potem zatwierdza je w ``POST /api/employer/offers/save``
    z otrzymanym ``offer_uuid`` w ciągu godziny. Do tego czasu oferta nie jest zapisana.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy pracodawca nie ma firmy,
            422 przy niepoprawnych danych (np. ``salary_min > salary_max``, brak miasta
            w ofercie niezdalnej, ``expires_at`` w przeszłości), słowie z blacklisty
            albo treści odrzuconej przez moduł AI, 429 po przekroczeniu limitu,
            502/503, gdy moduł AI albo Redis nie działa.
    """
    validate_text(body.title, blacklist_validator)
    validate_text(body.description, blacklist_validator)

    company = await get_own_company(db, user)

    return await offer_service.process_offer(company, body, ai_module_client, redis)


@router.post(
    "/save",
    response_model=JobOfferResponse,
    dependencies=[Depends(ai_module_rate_limit)],
    summary="Zapis oferty z zatwierdzonymi atrybutami",
)
async def save_offer(
    body: OfferSaveRequest,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
    redis: Redis = Depends(get_redis),
):
    """Zapisuje ofertę ze szkicu z ``/process`` z atrybutami zatwierdzonymi przez pracodawcę.

    Oferta jest od razu aktywna. Moduł AI zapisuje ją w tle, więc dopasowania
    kandydatów pojawiają się chwilę później.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy albo szkicu
            (lub wygasł), 409, gdy ta oferta jest już zapisana, 422 przy niepoprawnych
            atrybutach albo gdy ``expires_at`` ze szkicu już minęło, 429 po przekroczeniu
            limitu żądań do modułu AI, 502/503, gdy moduł AI albo Redis nie działa.
    """
    company = await get_own_company(db, user)

    return await offer_service.save_offer(db, company, body, ai_module_client, redis)


@router.put(
    "/close/{offer_id}", response_model=JobOfferResponse, summary="Zamknięcie własnej oferty"
)
async def close_offer(
    offer_id: UUID,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
):
    """Zamyka ofertę przed ``expires_at``, np. gdy rekrutacja się skończyła.

    Oferta dostaje status ``closed`` i znika z dopasowań i wyszukiwarki w module AI.
    Aplikacje na nią zostają. Zamknięcie już zamkniętej oferty niczego nie zmienia.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy albo takiej
            oferty w firmie, 502/503, gdy moduł AI nie działa (wtedy oferta zostaje otwarta).
    """
    company = await get_own_company(db, user)

    return await offer_service.close_offer(db, company, offer_id, ai_module_client)


@router.delete("/delete/{offer_id}", summary="Usunięcie własnej oferty")
async def delete_offer(
    offer_id: UUID,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
):
    """Usuwa ofertę firmy z bazy (razem z aplikacjami na nią) i z modułu AI (z dopasowaniami).

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy albo takiej
            oferty w firmie, 502/503, gdy moduł AI nie działa (wtedy oferta zostaje).
    """
    company = await get_own_company(db, user)
    await offer_service.delete_offer(db, company, offer_id, ai_module_client)

    return "Offer successfully deleted!"
