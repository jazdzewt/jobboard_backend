r"""Zakłada konto administratora; uruchamiany ręcznie na serwerze, przy działającej bazie.

Użycie (z katalogu projektu, Pythonem z .venv):
    .venv\Scripts\python scripts\create_admin_account.py

Celowo nie ma odpowiednika w API: żeby założyć admina, trzeba mieć dostęp do powłoki
na maszynie i do ``.env`` z hasłem bazy.
"""

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path

from fastapi import HTTPException
from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

# app.config czyta .env względem bieżącego katalogu
ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

from app.database import AsyncSessionLocal, engine, init_db
from app.models.domain import UserEntity, UserRole
from app.models.schemas import Password
from app.services.accounts import build_user


class CommandError(Exception):
    """Błąd, który przerywa skrypt i jest pokazywany użytkownikowi bez śladu stosu."""


def _validate(adapter: TypeAdapter[str], value: str) -> str:
    """Sprawdza wartość tymi samymi regułami co API."""
    try:
        return adapter.validate_python(value)
    except ValidationError as e:
        # Tylko komunikat: pełna treść wyjątku zawiera wpisaną wartość, czyli też hasło.
        raise CommandError(e.errors()[0]["msg"]) from None


def _read_credentials() -> tuple[str, str]:
    """Pyta o e-mail i hasło.

    Hasła nie da się podać w argumencie, bo zostałoby w historii powłoki i na liście
    procesów. Bez terminala ``getpass`` czytałby je z wejścia, więc wtedy odmawiamy.
    """
    if not sys.stdin.isatty():
        raise CommandError("This command must be run in an interactive terminal!")

    email = _validate(TypeAdapter(EmailStr), input("Admin email: ").strip()).lower()
    password = _validate(TypeAdapter(Password), getpass("Password: "))
    if getpass("Repeat password: ") != password:
        raise CommandError("Passwords do not match!")

    # Na ten adres przychodzą linki do resetu hasła, więc literówka mogłaby oddać konto
    # komuś obcemu. Baza jest pokazana, żeby nie pomylić lokalnej z produkcyjną.
    print(f"Database: {engine.url.host}:{engine.url.port}/{engine.url.database}")
    if input(f"Create admin account {email}? [y/N] ").strip().lower() != "y":
        raise CommandError("Cancelled, no account created.")
    return email, password


async def create_admin(email: str, password: str) -> UserEntity:
    """Zakłada konto admina z potwierdzonym adresem e-mail (bez wysyłania maila).

    Istniejącego konta nie zmienia: nie nadaje mu roli ani nowego hasła.

    Raises:
        CommandError: Gdy konto o tym adresie już istnieje.
    """
    try:
        await init_db()
        async with AsyncSessionLocal() as db:
            try:
                user = await build_user(db, email, password, UserRole.ADMIN)
                user.email_verified_at = datetime.now(UTC)
                db.add(user)
                await db.commit()
            except HTTPException as e:
                raise CommandError(e.detail) from None
            except IntegrityError:
                raise CommandError("Account with this email already exists!") from None
        return user
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    """Uruchamia skrypt i zwraca kod wyjścia."""
    argparse.ArgumentParser(description="Zakłada konto administratora.").parse_args(argv)

    try:
        email, password = _read_credentials()
        user = asyncio.run(create_admin(email, password))
    except CommandError as e:
        print(e, file=sys.stderr)
        return 1
    except (SQLAlchemyError, OSError) as e:
        # Sam typ błędu: treść może zawierać parametry zapytania, np. hash hasła.
        print(f"Database error ({type(e).__name__}), is it running?", file=sys.stderr)
        return 1
    except KeyboardInterrupt, EOFError:
        print("\nCancelled, no account created.", file=sys.stderr)
        return 1

    print(f"Admin account created: {user.email} (id: {user.id})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
