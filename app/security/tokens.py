"""Podpisane tokeny (JWT przez ``PyJWT``): dostępu, do resetu hasła i potwierdzenia e-maila.

Przeznaczenie tokenu jest w ``aud``, więc link z maila nie zadziała jako token dostępu
ani odwrotnie. ``ver`` to ``users.token_version`` z chwili wydania: gdy użytkownik zmieni
hasło, wersja rośnie i wszystkie wcześniejsze tokeny przestają działać. Dzięki temu link
do resetu jest jednorazowy bez zapisywania go w bazie. Link potwierdzający e-mail nie
ma wersji, tylko adres, więc działa także po zmianie hasła.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import jwt

from app.config import settings
from app.resources.constants import (
    ACCESS_TOKEN_MINUTES,
    EMAIL_VERIFICATION_TOKEN_HOURS,
    PASSWORD_RESET_TOKEN_MINUTES,
)

_JWT_ALGORITHM = "HS256"
_ACCESS = "access"
_PASSWORD_RESET = "password_reset"
_EMAIL_VERIFICATION = "email_verification"


@dataclass(frozen=True)
class TokenData:
    """Zawartość poprawnego tokenu. ``version`` trzeba jeszcze porównać z bazą."""

    user_id: UUID
    version: int


def _create(audience: str, user_id: UUID, lifetime: timedelta, **claims: Any) -> str:
    now = datetime.now(UTC)
    payload = claims | {
        "sub": str(user_id),
        "aud": audience,
        "iat": now,
        "exp": now + lifetime,
    }
    return jwt.encode(payload, settings.jwt_secret.get_secret_value(), _JWT_ALGORITHM)


def _decode(audience: str, token: str, claim: str) -> dict[str, Any] | None:
    """Zwraca zawartość tokenu (``sub`` jako UUID) albo ``None``, gdy jest nieważny."""
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[_JWT_ALGORITHM],
            audience=audience,
            options={"require": ["sub", "exp", "aud", claim]},
        )
        return payload | {"sub": UUID(payload["sub"])}
    except jwt.InvalidTokenError, ValueError:
        return None


def _decode_versioned(audience: str, token: str) -> TokenData | None:
    payload = _decode(audience, token, "ver")
    if payload is None or not isinstance(payload["ver"], int):
        return None
    return TokenData(user_id=payload["sub"], version=payload["ver"])


def create_access_token(user_id: UUID, version: int) -> str:
    """Tworzy token dostępu ważny ``ACCESS_TOKEN_MINUTES`` minut.

    Rola i blokada konta nie są w tokenie, tylko sprawdzane w bazie przy każdym
    żądaniu (``get_current_user``), więc zmiany działają od razu.
    """
    return _create(_ACCESS, user_id, timedelta(minutes=ACCESS_TOKEN_MINUTES), ver=version)


def decode_access_token(token: str) -> TokenData | None:
    """Zwraca zawartość tokenu dostępu albo ``None``, gdy token jest nieważny.

    Nieważny to: zły podpis, wygasły, uszkodzony, o innym przeznaczeniu albo bez
    wymaganych pól.
    """
    return _decode_versioned(_ACCESS, token)


def create_password_reset_token(user_id: UUID, version: int) -> str:
    """Tworzy token do linku resetu hasła, ważny ``PASSWORD_RESET_TOKEN_MINUTES`` minut."""
    return _create(
        _PASSWORD_RESET, user_id, timedelta(minutes=PASSWORD_RESET_TOKEN_MINUTES), ver=version
    )


def decode_password_reset_token(token: str) -> TokenData | None:
    """Zwraca zawartość tokenu z linku resetu albo ``None``, gdy token jest nieważny."""
    return _decode_versioned(_PASSWORD_RESET, token)


def create_email_verification_token(user_id: UUID, email: str) -> str:
    """Tworzy token do linku potwierdzającego e-mail (``EMAIL_VERIFICATION_TOKEN_HOURS``)."""
    lifetime = timedelta(hours=EMAIL_VERIFICATION_TOKEN_HOURS)
    return _create(_EMAIL_VERIFICATION, user_id, lifetime, email=email)


def decode_email_verification_token(token: str) -> tuple[UUID, str] | None:
    """Zwraca id użytkownika i potwierdzany adres albo ``None``, gdy token jest nieważny."""
    payload = _decode(_EMAIL_VERIFICATION, token, "email")
    return None if payload is None else (payload["sub"], payload["email"])
