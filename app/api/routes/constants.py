"""Endpointy ze stałymi słownikami dla frontendu (np. lista miast)."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.models.schemas import CityResponse
from app.resources.constants import (
    CITY_SEARCH_DEFAULT_LIMIT,
    CITY_SEARCH_MAX_LENGTH,
    CITY_SEARCH_MAX_LIMIT,
)
from app.services.cities import list_cities, search_cities

router = APIRouter()


@router.get("/cities", response_model=list[CityResponse], summary="Lista miast w Polsce")
async def get_cities(
    q: Annotated[
        str | None,
        Query(
            max_length=CITY_SEARCH_MAX_LENGTH,
            description="Wpisany tekst, np. 'krak' albo 'lodz'",
        ),
    ] = None,
    limit: Annotated[
        int, Query(ge=1, le=CITY_SEARCH_MAX_LIMIT, description="Maks. liczba podpowiedzi")
    ] = CITY_SEARCH_DEFAULT_LIMIT,
):
    """Bez ``q`` zwraca wszystkie miasta w Polsce (nazwa i województwo), alfabetycznie.

    Z ``q`` zwraca najwyżej ``limit`` podpowiedzi do autouzupełniania, od najlepiej
    pasujących; polskie znaki i wielkość liter nie mają znaczenia, a drobne literówki
    są tolerowane (zob. ``app.services.cities.search_cities``).

    Tylko te nazwy są przyjmowane jako ``preferred_city`` w profilu kandydata.
    Ta sama nazwa może wystąpić kilka razy, w różnych województwach.
    """
    if q is None:
        return list_cities()
    return search_cities(q, limit)
