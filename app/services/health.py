"""Sprawdzanie usług, od których zależy backend: baza, ClamAV, Redis i magazyn plików."""

import asyncio
import logging

from redis.asyncio import Redis
from sqlalchemy import text

from app.clients import antivirus
from app.clients.storage import Storage
from app.database import engine

logger = logging.getLogger(__name__)

_TIMEOUT = 5


async def _check_database():
    """Wykonuje ``SELECT 1``, by sprawdzić połączenie z bazą danych."""
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))


async def _check_clamav():
    """Wysyła ``PING`` do clamd, by sprawdzić, czy antywirus odpowiada."""
    await antivirus.ping()


async def _check_redis(redis: Redis):
    """Wysyła ``PING`` do Redisa, w którym limiter żądań trzyma liczniki."""
    await redis.ping()


async def _check_storage(storage: Storage):
    """Sprawdza, czy SeaweedFS odpowiada i bucket na pliki istnieje."""
    await storage.ping()


async def _run_check(name: str, check) -> str:
    """Uruchamia sprawdzenie z limitem czasu ``TIMEOUT`` sekund.

    Returns:
        ``"ok"``, ``"timeout"`` albo ``"error"``. Opis błędu trafia tylko do logów.
    """
    try:
        await asyncio.wait_for(check, timeout=_TIMEOUT)
        return "ok"
    except asyncio.TimeoutError:
        return "timeout"
    except Exception:
        logger.exception("Health check '%s' failed", name)
        return "error"


def all_ok(checks: dict[str, str]) -> bool:
    """Czy wszystkie sprawdzenia przeszły."""
    return all(result == "ok" for result in checks.values())


async def check_services(redis: Redis, storage: Storage) -> dict[str, str]:
    """Sprawdza równolegle wszystkie usługi i zwraca wynik każdej z nich."""
    checks = {
        "database": _check_database(),
        "clamav": _check_clamav(),
        "redis": _check_redis(redis),
        "storage": _check_storage(storage),
    }
    results = await asyncio.gather(*(_run_check(name, check) for name, check in checks.items()))
    return dict(zip(checks, results))
