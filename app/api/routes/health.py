"""Endpoint health-check sprawdzający bazę danych, ClamAV, Redisa i magazyn plików."""

import asyncio

from fastapi import APIRouter, Depends, Response
from redis.asyncio import Redis
from sqlalchemy import text

from app.clients import antivirus
from app.clients.storage import Storage
from app.database import engine
from app.dependencies import get_redis, get_storage

router = APIRouter()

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


async def _run_check(check) -> str:
    """Uruchamia sprawdzenie z limitem czasu ``TIMEOUT`` sekund.

    Returns:
        ``"ok"``, ``"timeout"`` albo ``"error: <opis>"``.
    """
    try:
        await asyncio.wait_for(check, timeout=_TIMEOUT)
        return "ok"
    except asyncio.TimeoutError:
        return "timeout"
    except Exception as e:
        return f"error: {e}"


@router.get("", summary="Stan aplikacji i usług zależnych")
async def health(
    response: Response,
    redis: Redis = Depends(get_redis),
    storage: Storage = Depends(get_storage),
):
    """Sprawdza równolegle bazę danych, ClamAV, Redisa i magazyn plików.

    Zwraca ogólny status (``ok``/``error``) i wynik każdego sprawdzenia. Gdy
    którekolwiek sprawdzenie nie przejdzie, kod odpowiedzi to 503, żeby
    monitoring i orkiestratory mogły reagować na sam kod HTTP.
    """
    database_status, clamav_status, redis_status, storage_status = await asyncio.gather(
        _run_check(_check_database()),
        _run_check(_check_clamav()),
        _run_check(_check_redis(redis)),
        _run_check(_check_storage(storage)),
    )

    checks = {
        "database": database_status,
        "clamav": clamav_status,
        "redis": redis_status,
        "storage": storage_status,
    }

    all_ok = all(result == "ok" for result in checks.values())

    if not all_ok:
        response.status_code = 503

    return {"status": "ok" if all_ok else "error", "checks": checks}
