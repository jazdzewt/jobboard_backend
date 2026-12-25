"""Endpointy ofert pracy pracodawcy: lista własnych ofert, przetworzenie treści przez moduł AI, zapis, edycja, przedłużanie, zamykanie i usuwanie."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.validation import validate_text
from app.clients.ai_module import AIModuleClient
from app.database import get_db
from app.dependencies import (
    get_ai_module_client,
    get_blacklist_validator,
    get_redis,
    require_role,
)
from app.models.domain import UserEntity, UserRole
from app.models.schemas import (
    ApplicationQuestion,
    EmployerOfferListParams,
    EmployerOfferListResponse,
    JobOfferCreateRequest,
    JobOfferDetailsResponse,
    JobOfferResponse,
    JobOfferUpdateRequest,
    MatchingCandidatesResponse,
    MatchPageParams,
    OfferDraftResponse,
    OfferExtendRequest,
    OfferSaveRequest,
    SaveStatusResponse,
)
from app.security.rate_limit import ai_module_rate_limit
from app.services import employer_offers as offer_service
from app.services.companies import get_approved_company, get_own_company
from app.validators.base import InputValidator

router = APIRouter()

_employer = require_role(UserRole.EMPLOYER)
_verified_employer = require_role(UserRole.EMPLOYER, verified_email=True)


def _validate_form(form: list[ApplicationQuestion], blacklist_validator: InputValidator) -> None:
    """Sprawdza z blacklistą treść pytań i opcji formularza aplikacyjnego."""
    for question in form:
        for text in (question.label, *question.options):
            validate_text(text, blacklist_validator)


@router.get("", response_model=EmployerOfferListResponse, summary="Własne oferty")
async def list_offers(
    params: Annotated[EmployerOfferListParams, Query()],
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
):
    """Zwraca oferty firmy od najnowszych, z liczbą aplikacji i nowych (nieotwartych) aplikacji.

    Obejmuje oferty zaplanowane, wygasłe i zamknięte; ``is_visible`` mówi, czy
    kandydaci widzą ofertę teraz. Treść i atrybuty oferty są w ``/attributes/{offer_id}``.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy.
    """
    company = await get_own_company(db, user)

    return await offer_service.list_offers(db, company, params)


@router.post(
    "/process",
    response_model=OfferDraftResponse,
    dependencies=[Depends(ai_module_rate_limit)],
    summary="Przetworzenie oferty i propozycja atrybutów",
)
async def process_offer(
    body: JobOfferCreateRequest,
    user: UserEntity = Depends(_verified_employer),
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
        HTTPException: 401/403 jak w ``require_role`` (także niepotwierdzony e-mail
            albo firma niezatwierdzona przez admina),
            404, gdy pracodawca nie ma firmy,
            422 przy niepoprawnych danych (np. ``salary_min > salary_max``, brak miasta
            w ofercie niezdalnej, ``expires_at`` w przeszłości), słowie z blacklisty
            albo treści odrzuconej przez moduł AI, 429 po przekroczeniu limitu,
            502/503, gdy moduł AI albo Redis nie działa.
    """
    validate_text(body.title, blacklist_validator)
    validate_text(body.description, blacklist_validator)
    _validate_form(body.application_form, blacklist_validator)

    company = await get_approved_company(db, user)

    return await offer_service.process_offer(company, body, ai_module_client, redis)


@router.post(
    "/save",
    response_model=JobOfferResponse,
    dependencies=[Depends(ai_module_rate_limit)],
    summary="Zapis oferty z zatwierdzonymi atrybutami",
)
async def save_offer(
    body: OfferSaveRequest,
    user: UserEntity = Depends(_verified_employer),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
    redis: Redis = Depends(get_redis),
):
    """Zapisuje ofertę ze szkicu z ``/process`` z atrybutami zatwierdzonymi przez pracodawcę.

    Oferta jest od razu aktywna. Moduł AI zapisuje ją w tle, więc dopasowania
    kandydatów pojawiają się chwilę później.

    Raises:
        HTTPException: 401/403 jak w ``require_role`` (także niepotwierdzony e-mail
            albo firma niezatwierdzona przez admina),
            404, gdy brak firmy albo szkicu
            (lub wygasł), 409, gdy ta oferta jest już zapisana, 422 przy niepoprawnych
            atrybutach albo gdy ``expires_at`` ze szkicu już minęło, 429 po przekroczeniu
            limitu żądań do modułu AI, 502/503, gdy moduł AI albo Redis nie działa.
    """
    company = await get_approved_company(db, user)

    return await offer_service.save_offer(db, company, body, ai_module_client, redis)


@router.get(
    "/save-status/{offer_id}",
    response_model=SaveStatusResponse,
    summary="Stan zapisu własnej oferty",
)
async def get_offer_save_status(
    offer_id: UUID,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
):
    """Mówi, czy moduł AI skończył zapis oferty zlecony przez ``/save``.

    To nie to samo co ``status`` oferty (``active``, ``closed``). Dopóki stan nie jest
    ``saved``, oferty nie ma w wyszukiwarce ani w dopasowaniach. Po ``failed`` trzeba ją
    usunąć i dodać od nowa.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy albo takiej
            oferty w firmie, 502/503, gdy moduł AI nie działa.
    """
    company = await get_own_company(db, user)

    return await offer_service.get_offer_save_status(db, company, offer_id, ai_module_client)


@router.get(
    "/attributes/{offer_id}",
    response_model=JobOfferDetailsResponse,
    summary="Własna oferta z atrybutami",
)
async def get_offer(
    offer_id: UUID,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
):
    """Zwraca ofertę firmy razem z atrybutami z modułu AI (kategorie, skille, doświadczenie).

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy albo takiej
            oferty w firmie, 409, gdy moduł AI jeszcze kończy zapis oferty, 502/503,
            gdy moduł AI nie działa.
    """
    company = await get_own_company(db, user)

    return await offer_service.get_offer_details(db, company, offer_id, ai_module_client)


@router.get(
    "/matches/{offer_id}",
    response_model=MatchingCandidatesResponse,
    summary="Kandydaci pasujący do własnej oferty (anonimowo)",
)
async def get_matching_candidates(
    offer_id: UUID,
    params: Annotated[MatchPageParams, Query()],
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
):
    """Zwraca najlepiej dopasowanych kandydatów, którzy nie aplikowali na ofertę.

    Tylko wynik z uzasadnieniem, kategorie i doświadczenie, bez danych osobowych
    i identyfikatorów. Kandydaci, którzy aplikowali, są w ``/api/employer/applications``.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy albo takiej
            oferty w firmie, 409, gdy moduł AI jeszcze kończy zapis oferty, 502/503,
            gdy moduł AI nie działa.
    """
    company = await get_own_company(db, user)

    return await offer_service.list_matching_candidates(
        db, company, offer_id, params, ai_module_client
    )


@router.patch(
    "/attributes/{offer_id}",
    response_model=JobOfferDetailsResponse,
    dependencies=[Depends(ai_module_rate_limit)],
    summary="Edycja własnej oferty",
)
async def update_offer(
    offer_id: UUID,
    body: JobOfferUpdateRequest,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
    blacklist_validator: InputValidator = Depends(get_blacklist_validator),
):
    """Zmienia podane pola oferty; pominięte zostają bez zmian.

    Treść (tytuł, opis) i atrybuty (kategorie, skille, doświadczenie) są zmieniane
    też w module AI, który moderuje tekst i liczy dopasowania od nowa. ``active_from``
    można przesunąć tylko przed startem publikacji; ``expires_at`` zmienia ``/extend``.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy albo takiej
            oferty w firmie, 409, gdy moduł AI jeszcze kończy zapis oferty albo oferta
            już wystartowała, a zmienia się ``active_from``, 422 przy
            niepoprawnych lub niespójnych danych, słowie z blacklisty albo treści
            odrzuconej przez moduł AI, 429 po przekroczeniu limitu żądań do modułu AI,
            502/503, gdy moduł AI nie działa (wtedy oferta się nie zmienia).
    """
    for text in (body.title, body.description):
        if text:
            validate_text(text, blacklist_validator)
    _validate_form(body.application_form or [], blacklist_validator)

    company = await get_own_company(db, user)

    return await offer_service.update_offer(db, company, offer_id, body, ai_module_client)


@router.put(
    "/extend/{offer_id}", response_model=JobOfferResponse, summary="Przedłużenie własnej oferty"
)
async def extend_offer(
    offer_id: UUID,
    body: OfferExtendRequest,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
):
    """Przesuwa koniec publikacji oferty (``expires_at``); w module AI chwilę później, w tle.

    Działa dla ofert aktywnych, zaplanowanych i wygasłych najwyżej
    ``OFFER_REOPEN_WINDOW_DAYS`` dni temu (wznowienie). Aplikacje na ofertę zostają.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy albo takiej
            oferty w firmie, 409, gdy oferta jest zamknięta albo wygasła zbyt dawno,
            422, gdy nowa data nie jest późniejsza od obecnej i od teraz albo jest dalej
            niż ``OFFER_MAX_DURATION_DAYS`` dni.
    """
    company = await get_own_company(db, user)

    return await offer_service.extend_offer(db, company, offer_id, body)


@router.put(
    "/close/{offer_id}", response_model=JobOfferResponse, summary="Zamknięcie własnej oferty"
)
async def close_offer(
    offer_id: UUID,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
):
    """Zamyka ofertę przed ``expires_at``, np. gdy rekrutacja się skończyła.

    Oferta dostaje status ``closed`` i od razu znika z wyszukiwarki, a moduł AI jest
    aktualizowany w tle.
    Aplikacje na nią zostają. Zamknięcie już zamkniętej oferty niczego nie zmienia.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy albo takiej
            oferty w firmie.
    """
    company = await get_own_company(db, user)

    return await offer_service.close_offer(db, company, offer_id)


@router.delete("/delete/{offer_id}", summary="Usunięcie własnej oferty")
async def delete_offer(
    offer_id: UUID,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
):
    """Usuwa ofertę firmy z bazy (razem z aplikacjami na nią), a w tle z modułu AI.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy albo takiej
            oferty w firmie.
    """
    company = await get_own_company(db, user)
    await offer_service.delete_offer(db, company, offer_id)

    return "Offer successfully deleted!"
