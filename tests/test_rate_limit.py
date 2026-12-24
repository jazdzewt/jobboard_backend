"""Testy limitu żądań i banów adresów IP na atrapie Redisa (``fakeredis``)."""

import re

import pytest
from fakeredis import FakeAsyncRedis, FakeServer
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient

from app.main import app
from app.resources.constants import BAN_SECONDS, BAN_THRESHOLD
from app.security.rate_limit import (
    RateLimiter,
    _LocalCounters,
    api_rate_limit,
    ban_key,
    check_ip_ban,
    client_id,
    register_rate_limit,
    violations_key,
)
from app.services import health as health_service

IP = "1.1.1.1"
CANDIDATE = {
    "email": "jan@example.com",
    "password": "tajnehaslo123",
    "first_name": "Jan",
    "last_name": "Kowalski",
}


def _request(ip: str = IP) -> Request:
    return Request({"type": "http", "client": (ip, 50000), "headers": []})


def _client(ip: str = IP) -> str:
    return client_id(_request(ip))


async def _hit(limiter: RateLimiter, redis, ip: str = IP) -> None:
    await limiter(_request(ip), redis=redis)


async def _reject(limiter: RateLimiter, redis, ip: str = IP) -> HTTPException:
    with pytest.raises(HTTPException) as error:
        await _hit(limiter, redis, ip)
    return error.value


# --- limit żądań ---


@pytest.mark.asyncio
async def test_allows_requests_up_to_limit(fake_redis) -> None:
    limiter = RateLimiter(scope="test", limit=3, window_seconds=60)

    for _ in range(3):
        await _hit(limiter, fake_redis)
    error = await _reject(limiter, fake_redis)

    assert error.status_code == 429
    assert error.headers == {"Retry-After": "60"}


@pytest.mark.asyncio
async def test_rejected_requests_do_not_extend_block(fake_redis) -> None:
    limiter = RateLimiter(scope="test", limit=1, window_seconds=60)
    await _hit(limiter, fake_redis)
    # Udajemy, że z okna zostało 5 s.
    await fake_redis.expire(limiter.key_for(_client()), 5)

    # Dwa odrzucenia: jeszcze bez bana (BAN_THRESHOLD >= 3).
    await _reject(limiter, fake_redis)
    error = await _reject(limiter, fake_redis)

    assert error.headers == {"Retry-After": "5"}


@pytest.mark.asyncio
async def test_limit_resets_when_window_expires(fake_redis) -> None:
    limiter = RateLimiter(scope="test", limit=1, window_seconds=60)
    await _hit(limiter, fake_redis)
    await _reject(limiter, fake_redis)

    await fake_redis.delete(limiter.key_for(_client()))  # tak wygląda wygaśnięcie klucza

    await _hit(limiter, fake_redis)


@pytest.mark.asyncio
async def test_limits_are_per_ip(fake_redis) -> None:
    limiter = RateLimiter(scope="test", limit=1, window_seconds=60)
    await _hit(limiter, fake_redis, "1.1.1.1")

    await _hit(limiter, fake_redis, "2.2.2.2")
    await _reject(limiter, fake_redis, "1.1.1.1")


@pytest.mark.asyncio
async def test_limits_are_per_scope(fake_redis) -> None:
    first = RateLimiter(scope="first", limit=1, window_seconds=60)
    second = RateLimiter(scope="second", limit=1, window_seconds=60)
    await _hit(first, fake_redis)

    await _hit(second, fake_redis)


@pytest.mark.asyncio
async def test_keys_do_not_contain_plain_ip(fake_redis) -> None:
    limiter = RateLimiter(scope="test", limit=1, window_seconds=60)
    keys: set[str] = set()
    # Pierwsze żądanie, wykroczenia i ban: po drodze powstają wszystkie rodzaje kluczy.
    for _ in range(1 + BAN_THRESHOLD):
        try:
            await _hit(limiter, fake_redis, "203.0.113.7")
        except HTTPException:
            pass
        keys |= {key.decode() for key in await fake_redis.keys("*")}

    client = _client("203.0.113.7")
    assert keys == {limiter.key_for(client), violations_key(client), ban_key(client)}
    assert all("203.0.113.7" not in key for key in keys)


@pytest.mark.asyncio
async def test_redis_unavailable_counts_locally() -> None:
    server = FakeServer()
    server.connected = False
    redis = FakeAsyncRedis(server=server)
    limiter = RateLimiter(scope="test", limit=2, window_seconds=60)

    for _ in range(2):
        await _hit(limiter, redis)
    assert (await _reject(limiter, redis)).status_code == 429
    await _hit(limiter, redis, ip="2.2.2.2")

    # Bana nie da się sprawdzić, więc żądanie przechodzi.
    await check_ip_ban(_request(), redis=redis)


def test_local_counters_expire_and_have_bounded_size(monkeypatch) -> None:
    counters = _LocalCounters()
    now = 1000.0
    monkeypatch.setattr("app.security.rate_limit.time.monotonic", lambda: now)

    assert counters.increment("a", 60) == (1, 60)
    assert counters.increment("a", 60) == (2, 60)
    now += 61
    assert counters.increment("a", 60)[0] == 1

    monkeypatch.setattr(_LocalCounters, "_MAX_KEYS", 5)
    for i in range(50):
        counters.increment(f"key{i}", 60)
    assert len(counters._counters) <= 5


def test_register_endpoints_share_limit(session) -> None:
    client = TestClient(app)
    for i in range(register_rate_limit.limit):
        url = "/api/accounts/register" if i % 2 else "/api/employer/accounts/register"
        client.post(url, json={})

    response = client.post("/api/accounts/register", json=CANDIDATE)

    assert response.status_code == 429
    assert "Retry-After" in response.headers
    session.commit.assert_not_awaited()


# --- bany ---


@pytest.mark.asyncio
async def test_ban_after_threshold_violations(fake_redis) -> None:
    limiter = RateLimiter(scope="test", limit=1, window_seconds=60)
    await _hit(limiter, fake_redis)

    for _ in range(BAN_THRESHOLD - 1):
        await _reject(limiter, fake_redis)
    assert not await fake_redis.exists(ban_key(_client()))

    error = await _reject(limiter, fake_redis)

    assert error.headers == {"Retry-After": str(BAN_SECONDS)}
    assert await fake_redis.ttl(ban_key(_client())) == BAN_SECONDS


@pytest.mark.asyncio
async def test_next_ban_needs_threshold_violations_again(fake_redis) -> None:
    limiter = RateLimiter(scope="test", limit=1, window_seconds=60)
    await _hit(limiter, fake_redis)
    for _ in range(BAN_THRESHOLD):
        await _reject(limiter, fake_redis)
    await fake_redis.delete(ban_key(_client()))  # tak wygląda koniec bana

    for _ in range(BAN_THRESHOLD - 1):
        error = await _reject(limiter, fake_redis)
        assert error.headers != {"Retry-After": str(BAN_SECONDS)}
    assert not await fake_redis.exists(ban_key(_client()))

    error = await _reject(limiter, fake_redis)
    assert error.headers == {"Retry-After": str(BAN_SECONDS)}
    assert await fake_redis.ttl(ban_key(_client())) == BAN_SECONDS


@pytest.mark.asyncio
async def test_violations_from_all_limiters_add_up(fake_redis) -> None:
    limiters = [RateLimiter(scope=f"s{i}", limit=1, window_seconds=60) for i in range(3)]
    for limiter in limiters:
        await _hit(limiter, fake_redis)

    for limiter in limiters[:BAN_THRESHOLD]:
        await _reject(limiter, fake_redis)

    assert await fake_redis.exists(ban_key(_client()))


@pytest.mark.asyncio
async def test_check_ip_ban_rejects_banned_ip_only(fake_redis) -> None:
    await fake_redis.set(ban_key(_client("1.1.1.1")), 1, ex=600)

    with pytest.raises(HTTPException) as error:
        await check_ip_ban(_request("1.1.1.1"), redis=fake_redis)
    await check_ip_ban(_request("2.2.2.2"), redis=fake_redis)

    assert error.value.status_code == 429
    assert error.value.headers == {"Retry-After": "600"}


def test_banned_ip_is_rejected_on_every_endpoint(session) -> None:
    client = TestClient(app)
    for _ in range(register_rate_limit.limit + BAN_THRESHOLD):
        client.post("/api/accounts/register", json={})

    for method, url in [
        ("POST", "/api/employer/accounts/register"),
        ("POST", "/api/accounts/register"),
        ("GET", "/api/health"),
    ]:
        response = client.request(method, url, json=CANDIDATE)
        assert response.status_code == 429, url
        assert response.headers["Retry-After"] == str(BAN_SECONDS)

    session.commit.assert_not_awaited()


# --- ogólny limit na całe API ---


def test_api_rate_limit_covers_endpoints(monkeypatch) -> None:
    monkeypatch.setattr(api_rate_limit, "limit", 2)
    client = TestClient(app)

    # Różne endpointy liczą się do jednego wspólnego limitu.
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/employer/accounts/company").status_code == 401
    response = client.get("/api/auth/me")

    assert response.status_code == 429
    assert "Retry-After" in response.headers


def test_api_rate_limit_skips_health(monkeypatch) -> None:
    async def ok(*_):
        pass

    for check in ("database", "clamav", "redis", "storage"):
        monkeypatch.setattr(health_service, f"_check_{check}", ok)
    monkeypatch.setattr(api_rate_limit, "limit", 1)
    client = TestClient(app)

    for _ in range(3):
        assert client.get("/api/health").status_code == 200


def test_every_endpoint_except_health_has_api_rate_limit(monkeypatch) -> None:
    # Pilnuje, żeby nowy router nie został dodany bez ogólnego limitu. Przy limicie 0
    # pierwsze żądanie dostaje 429, zanim zadziała logowanie czy walidacja danych.
    monkeypatch.setattr(api_rate_limit, "limit", 0)
    client = TestClient(app)

    checked = 0
    for path, methods in app.openapi()["paths"].items():
        if path.startswith("/api/health"):
            continue
        url = re.sub(r"\{[^}]+\}", "00000000-0000-0000-0000-000000000000", path)
        for method in methods:
            response = client.request(method.upper(), url)
            assert response.status_code == 429, f"{method.upper()} {path} has no api_rate_limit"
            checked += 1

    assert checked > 0
