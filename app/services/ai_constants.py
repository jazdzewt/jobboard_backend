"""Stałe z modułu AI (kategorie, doświadczenie, limity skilli) z pamięcią podręczną w Redisie."""

import logging

from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.clients.ai_module import AIModuleClient
from app.models.schemas import AttributeConstantsResponse
from app.resources.constants import AI_CONSTANTS_CACHE_SECONDS
from app.services.ai_errors import ai_errors

logger = logging.getLogger(__name__)

_CACHE_KEY = "constants:ai"


async def _read_cache(redis: Redis) -> AttributeConstantsResponse | None:
    try:
        raw = await redis.get(_CACHE_KEY)
    except RedisError:
        logger.warning("Redis unavailable, AI constants not read from cache")
        return None
    if raw is None:
        return None
    try:
        return AttributeConstantsResponse.model_validate_json(raw)
    except ValidationError:
        # Zapisane przez inną wersję backendu; zostanie nadpisane.
        return None


async def get_attribute_constants(
    ai_module_client: AIModuleClient, redis: Redis
) -> AttributeConstantsResponse:
    """Zwraca stałe z Redisa, a gdy ich tam nie ma, z modułu AI.

    Gdy Redis nie działa, pyta moduł AI bezpośrednio. Błędy modułu AI nie są zapamiętywane.

    Raises:
        HTTPException: 502/503, gdy stałych nie ma w Redisie, a moduł AI nie działa.
    """
    cached = await _read_cache(redis)
    if cached is not None:
        return cached

    with ai_errors("CV and offer"):
        values = await ai_module_client.get_constants()

    constants = AttributeConstantsResponse.model_validate(values)
    try:
        await redis.set(_CACHE_KEY, constants.model_dump_json(), ex=AI_CONSTANTS_CACHE_SECONDS)
    except RedisError:
        logger.warning("Redis unavailable, AI constants not cached")
    return constants
