"""Zależności FastAPI udostępniające zasoby tworzone w ``lifespan`` (``app.state``)."""

from fastapi import Request
from redis.asyncio import Redis


def get_redis(request: Request) -> Redis:
    """Klient Redisa (liczniki limitera żądań), utworzony przy starcie aplikacji."""
    return request.app.state.redis
