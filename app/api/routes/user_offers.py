"""Endpointy ofert: wyszukiwanie i podgląd (bez logowania) oraz oferty dopasowane do kandydata."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.ai_module import AIModuleClient
from app.database import get_db
from app.dependencies import get_ai_module_client, require_role
from app.models.domain import UserEntity, UserRole
from app.models.schemas import (
    MatchingOffersResponse,
    MatchPageParams,
    OfferPublicResponse,
    OfferSearchParams,
    OfferSearchResponse,
)
from app.services import offer_search

router = APIRouter()

_candidate = require_role(UserRole.CANDIDATE)


@router.get(
    "/search",
    response_model=OfferSearchResponse,
    summary="Wyszukiwanie ofert z filtrami",
)
async def search_offers(
    params: Annotated[OfferSearchParams, Query()],
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
):
    """Wyszukuje widoczne oferty (aktywne, od ``active_from`` do ``expires_at``); bez logowania.

    Filtry: skille (rozmyto), kategorie, doświadczenie, tryb pracy, miasto, rodzaj umowy,
    minimalne wynagrodzenie z okresem i waluta; wszystkie stosuje wyszukiwarka modułu AI.
    Listy podaje się przez powtórzenie parametru, np. ``?work_mode=remote&work_mode=hybrid``.
    Przy wyszukiwaniu po skillach wyniki są posortowane po trafności, bez skilli
    od najnowszych. Odpowiedź: ``total`` (wszystkie pasujące) i ``items`` (strona
    od ``offset``, najwyżej ``limit``).

    Raises:
        HTTPException: 422 przy niepoprawnych filtrach
            (np. nieznane miasto albo kategoria, ``salary_min`` bez ``salary_period``),
            502/503, gdy moduł AI nie działa.
    """
    return await offer_search.search_offers(db, params, ai_module_client)


# Przed "/{offer_id}", bo inaczej "matches" trafiałoby tam jako id oferty.
@router.get(
    "/matches",
    response_model=MatchingOffersResponse,
    summary="Oferty dopasowane do własnego CV",
)
async def get_matching_offers(
    params: Annotated[MatchPageParams, Query()],
    user: UserEntity = Depends(_candidate),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
):
    """Zwraca oferty najlepiej dopasowane do aktywnego CV, z uzasadnieniem wyniku.

    Bez ofert, na które kandydat już aplikował albo których wymagań nie spełnia.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy kandydat nie ma aktywnego
            CV, 409, gdy moduł AI jeszcze kończy jego zapis, 502/503, gdy moduł AI nie działa.
    """
    return await offer_search.list_matching_offers(db, user, params, ai_module_client)


@router.get(
    "/{offer_id}",
    response_model=OfferPublicResponse,
    summary="Podgląd oferty",
)
async def get_offer(
    offer_id: UUID,
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
):
    """Zwraca widoczną ofertę z opisem, firmą i atrybutami (kategorie, skille, doświadczenie).

    Nie wymaga logowania.

    Raises:
        HTTPException: 404, gdy oferty nie ma albo nie jest
            widoczna, 409, gdy moduł AI jeszcze kończy jej zapis, 502/503, gdy moduł AI
            nie działa.
    """
    return await offer_search.get_public_offer(db, offer_id, ai_module_client)
