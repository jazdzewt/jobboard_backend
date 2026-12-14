"""Hashowanie i weryfikacja haseł (Argon2 przez ``pwdlib``)."""

import asyncio

from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

# Algorytm wpisany jawnie zamiast ``PasswordHash.recommended()``: gdyby nowa wersja
# ``pwdlib`` zmieniła tam domyślny hasher, zapisane hashe Argon2 przestałyby się
# weryfikować. Przy zmianie algorytmu nowy hasher trzeba dodać na początku krotki,
# a Argon2 zostawić za nim, żeby stare hasła dalej działały.
_password_hash = PasswordHash((Argon2Hasher(),))

# Hash, z którym porównujemy hasło, gdy konta nie ma. Bez tego odpowiedź dla
# nieistniejącego e-maila byłaby wyraźnie szybsza i zdradzałaby, które konta istnieją.
_DUMMY_HASH = _password_hash.hash("dummy-password-for-timing")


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

    Przy ``password_hash`` równym ``None`` (brak konta) i tak liczy hash na atrapie, żeby czas odpowiedzi był taki sam, i zwraca ``False``.

    Returns:
        ``(czy_hasło_pasuje, nowy_hash_albo_None)``. Nowy hash trzeba zapisać
        w miejsce starego (np. po zmianie parametrów Argon2).
    """
    if password_hash is None:
        await asyncio.to_thread(_password_hash.verify, password, _DUMMY_HASH)
        return False, None

    return await asyncio.to_thread(_password_hash.verify_and_update, password, password_hash)
