"""Hashowanie i weryfikacja haseł (Argon2 przez ``pwdlib``)."""

import asyncio

from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

# Algorytm wpisany jawnie zamiast ``PasswordHash.recommended()``: gdyby nowa wersja
# ``pwdlib`` zmieniła tam domyślny hasher, zapisane hashe Argon2 przestałyby się
# weryfikować. Przy zmianie algorytmu nowy hasher trzeba dodać na początku krotki,
# a Argon2 zostawić za nim, żeby stare hasła dalej działały.
_password_hash = PasswordHash((Argon2Hasher(),))


async def hash_password(password: str) -> str:
    """Zwraca hash Argon2 hasła.

    Argon2 celowo zużywa dużo CPU, więc liczy się w osobnym wątku, żeby nie
    blokować pętli zdarzeń.
    """
    return await asyncio.to_thread(_password_hash.hash, password)


async def verify_password(password: str, password_hash: str) -> bool:
    """Sprawdza, czy hasło pasuje do zapisanego hasha."""
    return await asyncio.to_thread(_password_hash.verify, password, password_hash)
