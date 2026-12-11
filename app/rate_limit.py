"""Limit liczby żądań z jednego adresu IP, z licznikami w Redisie.

Algorytm: stałe okno. Pierwsze żądanie tworzy licznik z czasem życia
``window_seconds``, kolejne go zwiększają (``INCR`` jest atomowy, więc działa
przy wielu procesach i instancjach). Odrzucone żądania nie przedłużają blokady,
bo czas życia jest ustawiany tylko raz (``EXPIRE ... NX``, Redis 7+).
Wada stałego okna: na granicy dwóch okien da się wysłać do ``2 * limit`` żądań.

Adres IP trafia do klucza jako HMAC z ``RATE_LIMIT_SECRET``, więc w Redisie
nie ma adresów jawnym tekstem (zwykły SHA-256 adresu IPv4 da się odwrócić).

Gdy Redis nie odpowiada, żądanie jest przepuszczane, a błąd logowany
(lepiej chwilowo bez limitu niż bez rejestracji).

Za reverse proxy (nginx itp.) ``request.client.host`` to adres proxy, więc
uvicorn musi dostać ``--proxy-headers --forwarded-allow-ips=<adres proxy>``,
inaczej wszyscy użytkownicy dzielą jeden limit.
"""

import hashlib
import hmac
import logging

from fastapi import Depends, HTTPException, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import settings
from app.dependencies import get_redis

logger = logging.getLogger(__name__)


def _hash_ip(ip: str) -> str:
    secret = settings.rate_limit_secret.get_secret_value().encode()
    return hmac.new(secret, ip.encode(), hashlib.sha256).hexdigest()


class RateLimiter:
    """Zależność FastAPI: najwyżej ``limit`` żądań z jednego IP w oknie ``window_seconds``.

    Jedna instancja może chronić kilka endpointów; mają wtedy wspólny limit.
    ``scope`` odróżnia klucze różnych limiterów w Redisie.
    Po przekroczeniu zwraca 429 z nagłówkiem ``Retry-After``.
    """

    def __init__(self, scope: str, limit: int, window_seconds: int):
        self.scope = scope
        self.limit = limit
        self.window_seconds = window_seconds

    def key_for(self, ip: str) -> str:
        """Klucz licznika w Redisie dla danego adresu IP."""
        return f"ratelimit:{self.scope}:{_hash_ip(ip)}"

    async def __call__(self, request: Request, redis: Redis = Depends(get_redis)) -> None:
        ip = request.client.host if request.client else "unknown"
        key = self.key_for(ip)

        try:
            async with redis.pipeline(transaction=True) as pipe:
                pipe.incr(key)
                pipe.expire(key, self.window_seconds, nx=True)
                count, _ = await pipe.execute()

            if count <= self.limit:
                return

            ttl = await redis.ttl(key)
        except RedisError:
            logger.exception(
                "Rate limiter '%s': Redis unavailable, request let through", self.scope
            )
            return

        raise HTTPException(
            429,
            "Too many requests, try again later!",
            # TTL < 1, gdy klucz właśnie wygasł; klient i tak powinien chwilę poczekać.
            headers={"Retry-After": str(max(ttl, 1))},
        )


# Wspólny limit dla rejestracji kandydata i pracodawcy.
register_rate_limit = RateLimiter(scope="register", limit=10, window_seconds=3600)
