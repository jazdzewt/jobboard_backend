"""Publiczny health-check dla monitoringu: działa albo nie, bez szczegółów."""

from fastapi import APIRouter, Depends, Response
from redis.asyncio import Redis

from app.clients.storage import Storage
from app.dependencies import get_redis, get_storage
from app.services.health import all_ok, check_services

router = APIRouter()


@router.get("", summary="Czy aplikacja działa")
async def health(
    response: Response,
    redis: Redis = Depends(get_redis),
    storage: Storage = Depends(get_storage),
):
    """Sprawdza bazę danych, ClamAV, Redisa i magazyn plików i zwraca sam ogólny status.

    Gdy któreś sprawdzenie nie przejdzie, kod odpowiedzi to 503, żeby monitoring mógł
    reagować na sam kod HTTP. Wynik każdego sprawdzenia widzi tylko admin
    (``GET /api/admin/health``).
    """
    ok = all_ok(await check_services(redis, storage))
    if not ok:
        response.status_code = 503

    return {"status": "ok" if ok else "error"}
