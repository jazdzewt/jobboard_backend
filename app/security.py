"""Hasła (Argon2 przez ``pwdlib``) i tokeny dostępu (JWT przez ``PyJWT``)."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.config import settings
from app.resources.constants import ACCESS_TOKEN_MINUTES

# Algorytm wpisany jawnie zamiast ``PasswordHash.recommended()``: gdyby nowa wersja
# ``pwdlib`` zmieniła tam domyślny hasher, zapisane hashe Argon2 przestałyby się
# weryfikować. Przy zmianie algorytmu nowy hasher trzeba dodać na początku krotki,
# a Argon2 zostawić za nim, żeby stare hasła dalej działały.
_password_hash = PasswordHash((Argon2Hasher(),))

# Hash, z którym porównujemy hasło, gdy konta nie ma. Bez tego odpowiedź dla
# nieistniejącego e-maila byłaby wyraźnie szybsza i zdradzałaby, które konta istnieją.
_DUMMY_HASH = _password_hash.hash("dummy-password-for-timing")

_JWT_ALGORITHM = "HS256"


async def hash_password(password: str) -> str:
    """Zwraca hash Argon2 hasła.

    Argon2 celowo zużywa dużo CPU, więc liczy się w osobnym wątku, żeby nie
    blokować pętli zdarzeń.
    """
    return await asyncio.to_thread(_password_hash.hash, password)


async def verify_password(password: str, password_hash: str) -> bool:
    """Sprawdza, czy hasło pasuje do zapisanego hasha."""
    return await asyncio.to_thread(_password_hash.verify, password, password_hash)


async def verify_and_update_password(
    password: str, password_hash: str | None
) -> tuple[bool, str | None]:
    """Sprawdza hasło i zwraca nowy hash, jeśli zapisany jest przestarzały.

    Przy ``password_hash`` równym ``None`` (brak konta albo konto tylko przez OAuth)
    i tak liczy hash na atrapie, żeby czas odpowiedzi był taki sam, i zwraca ``False``.

    Returns:
        ``(czy_hasło_pasuje, nowy_hash_albo_None)``. Nowy hash trzeba zapisać
        w miejsce starego (np. po zmianie parametrów Argon2).
    """
    if password_hash is None:
        await asyncio.to_thread(_password_hash.verify, password, _DUMMY_HASH)
        return False, None

    return await asyncio.to_thread(_password_hash.verify_and_update, password, password_hash)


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
