"""Testy limitu liczby żądań z jednego adresu IP na atrapie Redisa (``fakeredis``)."""

import pytest
from fakeredis import FakeAsyncRedis, FakeServer
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient

from app.main import app
from app.rate_limit import RateLimiter, register_rate_limit

IP = "1.1.1.1"


def _request(ip: str) -> Request:
    return Request({"type": "http", "client": (ip, 50000), "headers": []})


async def _hit(limiter: RateLimiter, redis, ip: str = IP) -> None:
    await limiter(_request(ip), redis=redis)


@pytest.mark.asyncio
async def test_allows_requests_up_to_limit(fake_redis) -> None:
    limiter = RateLimiter(scope="test", limit=3, window_seconds=60)

    for _ in range(3):
        await _hit(limiter, fake_redis)

    with pytest.raises(HTTPException) as error:
        await _hit(limiter, fake_redis)

    assert error.value.status_code == 429
    assert error.value.headers == {"Retry-After": "60"}


@pytest.mark.asyncio
async def test_rejected_requests_do_not_extend_block(fake_redis) -> None:
    limiter = RateLimiter(scope="test", limit=1, window_seconds=60)
    await _hit(limiter, fake_redis)
    # Udajemy, że z okna zostało 5 s.
    await fake_redis.expire(limiter.key_for(IP), 5)

    for _ in range(3):
        with pytest.raises(HTTPException) as error:
            await _hit(limiter, fake_redis)

    assert error.value.headers == {"Retry-After": "5"}


@pytest.mark.asyncio
async def test_limit_resets_when_window_expires(fake_redis) -> None:
    limiter = RateLimiter(scope="test", limit=1, window_seconds=60)
    await _hit(limiter, fake_redis)
    with pytest.raises(HTTPException):
        await _hit(limiter, fake_redis)

    await fake_redis.delete(limiter.key_for(IP))  # tak wygląda wygaśnięcie klucza

    await _hit(limiter, fake_redis)


@pytest.mark.asyncio
async def test_limits_are_per_ip(fake_redis) -> None:
    limiter = RateLimiter(scope="test", limit=1, window_seconds=60)
    await _hit(limiter, fake_redis, "1.1.1.1")

    await _hit(limiter, fake_redis, "2.2.2.2")

    with pytest.raises(HTTPException):
        await _hit(limiter, fake_redis, "1.1.1.1")


@pytest.mark.asyncio
async def test_limits_are_per_scope(fake_redis) -> None:
    first = RateLimiter(scope="first", limit=1, window_seconds=60)
    second = RateLimiter(scope="second", limit=1, window_seconds=60)
    await _hit(first, fake_redis)

    await _hit(second, fake_redis)


@pytest.mark.asyncio
async def test_key_does_not_contain_plain_ip(fake_redis) -> None:
    limiter = RateLimiter(scope="test", limit=1, window_seconds=60)
    await _hit(limiter, fake_redis, "203.0.113.7")

    keys = [key.decode() for key in await fake_redis.keys("*")]

    assert keys == [limiter.key_for("203.0.113.7")]
    assert keys[0].startswith("ratelimit:test:")
    assert "203.0.113.7" not in keys[0]


@pytest.mark.asyncio
async def test_redis_unavailable_lets_request_through() -> None:
    server = FakeServer()
    server.connected = False
    redis = FakeAsyncRedis(server=server)
    limiter = RateLimiter(scope="test", limit=1, window_seconds=60)

    for _ in range(3):
        await _hit(limiter, redis)


def test_register_endpoints_share_limit(session) -> None:
    client = TestClient(app)
    for i in range(register_rate_limit.limit):
        url = "/api/accounts/register" if i % 2 else "/api/employer/accounts/register"
        client.post(url, json={})

    response = client.post(
        "/api/accounts/register",
        json={
            "email": "jan@example.com",
            "password": "tajnehaslo123",
            "first_name": "Jan",
            "last_name": "Kowalski",
        },
    )

    assert response.status_code == 429
    assert "Retry-After" in response.headers
    session.commit.assert_not_awaited()
