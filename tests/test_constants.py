"""Testy stałych dla frontendu: z backendu i z modułu AI (z pamięcią podręczną w Redisie)."""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from app.clients.ai_module import AIModuleClient, AIServiceError, AIServiceResponseError
from app.main import app
from app.resources.constants import (
    AI_CONSTANTS_CACHE_SECONDS,
    API_RATE_LIMIT,
    MAX_CV_BYTES,
    PASSWORD_MIN_LENGTH,
)
from app.services.ai_constants import _CACHE_KEY, get_attribute_constants

client = TestClient(app)

URL = "/api/constants"
ATTRIBUTES_URL = "/api/constants/attributes"

ATTRIBUTES = {
    "job_categories": ["Engineering & Architecture", "Marketing", "Other"],
    "max_job_categories": 3,
    "experience_levels": ["0", "0-2", "3-5", "5+"],
    "max_skills": 20,
    "max_skill_length": 20,
}


def test_backend_constants_do_not_need_ai_module(fake_ai_module_client) -> None:
    response = client.get(URL)

    assert response.status_code == 200
    assert response.headers["Cache-Control"].startswith("public, max-age=")
    body = response.json()
    assert body["password_min_length"] == PASSWORD_MIN_LENGTH
    assert body["max_cv_bytes"] == MAX_CV_BYTES
    assert body["work_modes"] == ["remote", "hybrid", "office"]
    assert body["contract_types"] == ["uop", "b2b", "zlecenie"]
    assert body["salary_periods"] == ["hour", "month", "year"]
    fake_ai_module_client.get_constants.assert_not_awaited()


def test_attributes_are_fetched_once_and_cached(fake_ai_module_client) -> None:
    first, second = client.get(ATTRIBUTES_URL), client.get(ATTRIBUTES_URL)

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json() == ATTRIBUTES
    fake_ai_module_client.get_constants.assert_awaited_once()


@pytest.mark.asyncio
async def test_cache_expires(fake_redis, fake_ai_module_client) -> None:
    await get_attribute_constants(fake_ai_module_client, fake_redis)

    assert 0 < await fake_redis.ttl(_CACHE_KEY) <= AI_CONSTANTS_CACHE_SECONDS


@pytest.mark.asyncio
async def test_invalid_cache_is_replaced(fake_redis, fake_ai_module_client) -> None:
    await fake_redis.set(_CACHE_KEY, "{}")

    result = await get_attribute_constants(fake_ai_module_client, fake_redis)

    assert result.model_dump() == ATTRIBUTES
    assert await fake_redis.get(_CACHE_KEY) != b"{}"


@pytest.mark.asyncio
async def test_redis_failure_falls_back_to_ai_module(fake_ai_module_client) -> None:
    redis = MagicMock()
    redis.get = AsyncMock(side_effect=RedisConnectionError())
    redis.set = AsyncMock(side_effect=RedisConnectionError())

    result = await get_attribute_constants(fake_ai_module_client, redis)

    assert result.model_dump() == ATTRIBUTES


@pytest.mark.parametrize(
    ("error", "status_code"),
    [(AIServiceError("down"), 503), (AIServiceResponseError(500, "boom"), 502)],
)
def test_ai_module_error_is_not_cached(fake_ai_module_client, error, status_code) -> None:
    values = fake_ai_module_client.get_constants.return_value
    fake_ai_module_client.get_constants.side_effect = [error, values]

    failed = client.get(ATTRIBUTES_URL)

    assert failed.status_code == status_code
    assert "Cache-Control" not in failed.headers
    assert client.get(ATTRIBUTES_URL).status_code == 200


@pytest.mark.parametrize("url", [URL, ATTRIBUTES_URL])
def test_constants_are_rate_limited(url) -> None:
    statuses = [client.get(url).status_code for _ in range(API_RATE_LIMIT + 1)]

    assert statuses == [200] * API_RATE_LIMIT + [429]


@pytest.mark.asyncio
async def test_client_reads_ai_module_constants() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=ATTRIBUTES)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://ai") as http:
        result = await AIModuleClient(http).get_constants()

    assert result == ATTRIBUTES
    assert [(r.method, r.url.path) for r in seen] == [("GET", "/constants")]
