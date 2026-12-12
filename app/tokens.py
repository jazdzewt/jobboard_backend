"""Tokeny dostępu (JWT przez ``PyJWT``)."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt

from app.config import settings
from app.resources.constants import ACCESS_TOKEN_MINUTES

_JWT_ALGORITHM = "HS256"


def create_access_token(user_id: UUID) -> str:
    """Tworzy podpisany token dostępu (JWT) ważny ``ACCESS_TOKEN_MINUTES`` minut.

    Token zawiera tylko id użytkownika. Rola i blokada konta są sprawdzane
    w bazie przy każdym żądaniu (``get_current_user``), więc zmiany działają od razu.
    """
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(minutes=ACCESS_TOKEN_MINUTES),
    }
    return jwt.encode(payload, settings.jwt_secret.get_secret_value(), _JWT_ALGORITHM)


def decode_access_token(token: str) -> UUID | None:
    """Zwraca id użytkownika z tokenu albo ``None``, gdy token jest nieważny.

    Nieważny to: zły podpis, wygasły, uszkodzony albo bez poprawnego ``sub``.
    """
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[_JWT_ALGORITHM],
            options={"require": ["sub", "exp"]},
        )
        return UUID(payload["sub"])
    except jwt.InvalidTokenError, ValueError:
        return None
