"""Publiczne endpointy ofert: wyszukiwanie z filtrami i podgląd oferty (bez logowania)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.ai_module import AIModuleClient
from app.database import get_db
from app.dependencies import get_ai_module_client
from app.models.schemas import OfferPublicResponse, OfferSearchParams, OfferSearchResponse
from app.services import offer_search

router = APIRouter()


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
