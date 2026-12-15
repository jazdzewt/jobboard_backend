"""Endpointy ze stałymi dla frontendu: limity i listy wartości, także z modułu AI, oraz miasta."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from redis.asyncio import Redis

from app.clients.ai_module import AIModuleClient
from app.dependencies import get_ai_module_client, get_redis
from app.models.domain import ApplicationQuestionType, ContractType, SalaryPeriod, WorkMode
from app.models.schemas import AttributeConstantsResponse, CityResponse, ConstantsResponse
from app.resources.constants import (
    ALLOWED_LOGO_CONTENT_TYPES,
    APPLICATION_LONG_TEXT_MAX_LENGTH,
    APPLICATION_MAX_OPTIONS,
    APPLICATION_MAX_QUESTIONS,
    APPLICATION_OPTION_MAX_LENGTH,
    APPLICATION_QUESTION_MAX_LENGTH,
    APPLICATION_SHORT_TEXT_MAX_LENGTH,
    CANDIDATE_NAME_MAX_LENGTH,
    CITY_SEARCH_DEFAULT_LIMIT,
    CITY_SEARCH_MAX_LENGTH,
    CITY_SEARCH_MAX_LIMIT,
    COMPANY_DESCRIPTION_MAX_LENGTH,
    COMPANY_NAME_MAX_LENGTH,
    CONSTANTS_BROWSER_CACHE_SECONDS,
    MAX_CV_BYTES,
    MAX_LOGO_BYTES,
    OFFER_DESCRIPTION_MAX_LENGTH,
    OFFER_MAX_DURATION_DAYS,
    OFFER_MAX_START_DELAY_DAYS,
    OFFER_REOPEN_WINDOW_DAYS,
    OFFER_SALARY_MAX,
    OFFER_SEARCH_MAX_LIMIT,
    OFFER_SEARCH_MAX_OFFSET,
    OFFER_TITLE_MAX_LENGTH,
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
)
from app.services.ai_constants import get_attribute_constants
from app.services.cities import list_cities, search_cities

router = APIRouter()

_CACHE_CONTROL = f"public, max-age={CONSTANTS_BROWSER_CACHE_SECONDS}"


@router.get("", response_model=ConstantsResponse, summary="Limity i listy wartości backendu")
async def get_constants(response: Response):
    """Zwraca limity pól i plików oraz dozwolone wartości (tryb pracy, umowa, okres płacy).

    Nie zależy od modułu AI; jego stałe są w ``/api/constants/attributes``.
    """
    response.headers["Cache-Control"] = _CACHE_CONTROL
    return ConstantsResponse(
        password_min_length=PASSWORD_MIN_LENGTH,
        password_max_length=PASSWORD_MAX_LENGTH,
        candidate_name_max_length=CANDIDATE_NAME_MAX_LENGTH,
        company_name_max_length=COMPANY_NAME_MAX_LENGTH,
        company_description_max_length=COMPANY_DESCRIPTION_MAX_LENGTH,
        max_logo_bytes=MAX_LOGO_BYTES,
        allowed_logo_content_types=list(ALLOWED_LOGO_CONTENT_TYPES),
        max_cv_bytes=MAX_CV_BYTES,
        work_modes=list(WorkMode),
        contract_types=list(ContractType),
        salary_periods=list(SalaryPeriod),
        offer_title_max_length=OFFER_TITLE_MAX_LENGTH,
        offer_description_max_length=OFFER_DESCRIPTION_MAX_LENGTH,
        offer_salary_max=OFFER_SALARY_MAX,
        offer_max_duration_days=OFFER_MAX_DURATION_DAYS,
        offer_max_start_delay_days=OFFER_MAX_START_DELAY_DAYS,
        offer_reopen_window_days=OFFER_REOPEN_WINDOW_DAYS,
        offer_search_max_limit=OFFER_SEARCH_MAX_LIMIT,
        offer_search_max_offset=OFFER_SEARCH_MAX_OFFSET,
        city_search_max_length=CITY_SEARCH_MAX_LENGTH,
        application_question_types=list(ApplicationQuestionType),
        application_max_questions=APPLICATION_MAX_QUESTIONS,
        application_question_max_length=APPLICATION_QUESTION_MAX_LENGTH,
        application_max_options=APPLICATION_MAX_OPTIONS,
        application_option_max_length=APPLICATION_OPTION_MAX_LENGTH,
        application_short_text_max_length=APPLICATION_SHORT_TEXT_MAX_LENGTH,
        application_long_text_max_length=APPLICATION_LONG_TEXT_MAX_LENGTH,
    )


@router.get(
    "/attributes",
    response_model=AttributeConstantsResponse,
    summary="Kategorie, doświadczenie i limity skilli",
)
async def get_attributes(
    response: Response,
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
    redis: Redis = Depends(get_redis),
):
    """Zwraca dozwolone atrybuty CV i ofert, pobrane z modułu AI i trzymane godzinę w Redisie.

    Raises:
        HTTPException: 502/503, gdy stałych nie ma w Redisie, a moduł AI nie działa.
    """
    constants = await get_attribute_constants(ai_module_client, redis)
    response.headers["Cache-Control"] = _CACHE_CONTROL
    return constants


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
