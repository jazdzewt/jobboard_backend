"""Endpoint health-check sprawdzający połączenie z bazą danych i ClamAV."""

import asyncio

from fastapi import APIRouter, Response
from sqlalchemy import text

from app import antivirus
from app.database import engine

router = APIRouter()

_TIMEOUT = 5


async def _check_database():
    """Wykonuje ``SELECT 1``, by sprawdzić połączenie z bazą danych."""
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))


async def _check_clamav():
    """Wysyła ``PING`` do clamd, by sprawdzić, czy antywirus odpowiada."""
    await antivirus.ping()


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
async def health(response: Response):
    """Sprawdza równolegle połączenie z bazą danych i z ClamAV.

    Zwraca ogólny status (``ok``/``error``) i wynik każdego sprawdzenia. Gdy
    którekolwiek sprawdzenie nie przejdzie, kod odpowiedzi to 503, żeby
    monitoring i orkiestratory mogły reagować na sam kod HTTP.
    """
    database, clamav = await asyncio.gather(
        _run_check(_check_database()),
        _run_check(_check_clamav()),
    )

    checks = {
        "database": database,
        "clamav": clamav,
    }

    all_ok = all(result == "ok" for result in checks.values())

    if not all_ok:
        response.status_code = 503

    return {"status": "ok" if all_ok else "error", "checks": checks}
