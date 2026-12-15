"""Podpisane tokeny (JWT przez ``PyJWT``): dostępu i do resetu hasła.

Przeznaczenie tokenu jest w ``aud``, więc link z maila nie zadziała jako token dostępu
ani odwrotnie. ``ver`` to ``users.token_version`` z chwili wydania: gdy użytkownik zmieni
hasło, wersja rośnie i wszystkie wcześniejsze tokeny przestają działać. Dzięki temu link
do resetu jest jednorazowy bez zapisywania go w bazie.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt

from app.config import settings
from app.resources.constants import ACCESS_TOKEN_MINUTES, PASSWORD_RESET_TOKEN_MINUTES

_JWT_ALGORITHM = "HS256"
_ACCESS = "access"
_PASSWORD_RESET = "password_reset"


@dataclass(frozen=True)
class TokenData:
    """Zawartość poprawnego tokenu. ``version`` trzeba jeszcze porównać z bazą."""

    user_id: UUID
    version: int


def _create(audience: str, user_id: UUID, version: int, minutes: int) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "aud": audience,
        "ver": version,
        "iat": now,
        "exp": now + timedelta(minutes=minutes),
    }
    return jwt.encode(payload, settings.jwt_secret.get_secret_value(), _JWT_ALGORITHM)


def _decode(audience: str, token: str) -> TokenData | None:
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[_JWT_ALGORITHM],
            audience=audience,
            options={"require": ["sub", "exp", "aud", "ver"]},
        )
        return TokenData(user_id=UUID(payload["sub"]), version=int(payload["ver"]))
    except jwt.InvalidTokenError, ValueError, TypeError:
        return None


def create_access_token(user_id: UUID, version: int) -> str:
    """Tworzy token dostępu ważny ``ACCESS_TOKEN_MINUTES`` minut.

    Rola i blokada konta nie są w tokenie, tylko sprawdzane w bazie przy każdym
    żądaniu (``get_current_user``), więc zmiany działają od razu.
    """
    return _create(_ACCESS, user_id, version, ACCESS_TOKEN_MINUTES)


def decode_access_token(token: str) -> TokenData | None:
    """Zwraca zawartość tokenu dostępu albo ``None``, gdy token jest nieważny.

    Nieważny to: zły podpis, wygasły, uszkodzony, o innym przeznaczeniu albo bez
    wymaganych pól.
    """
    return _decode(_ACCESS, token)


def create_password_reset_token(user_id: UUID, version: int) -> str:
    """Tworzy token do linku resetu hasła, ważny ``PASSWORD_RESET_TOKEN_MINUTES`` minut."""
    return _create(_PASSWORD_RESET, user_id, version, PASSWORD_RESET_TOKEN_MINUTES)


def decode_password_reset_token(token: str) -> TokenData | None:
    """Zwraca zawartość tokenu z linku resetu albo ``None``, gdy token jest nieważny."""
    return _decode(_PASSWORD_RESET, token)
