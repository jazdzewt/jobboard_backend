"""Wspólna logika zakładania i usuwania kont."""

from uuid import uuid4

from fastapi import HTTPException
from redis.asyncio import Redis
from sqlalchemy import delete, exists, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.domain import OutboxKind, UserEntity, UserRole
from app.security.passwords import hash_password, verify_and_update_password
from app.security.rate_limit import account_mail_limit
from app.services.outbox import enqueue

# Jedyna odpowiedź na rejestrację, także gdy adres jest zajęty.
REGISTRATION_ACCEPTED = "Registration accepted, check your email to continue!"


async def build_user(email: str, password: str, role: UserRole) -> UserEntity:
    """Tworzy (jeszcze niezapisanego) użytkownika z zahashowanym hasłem."""
    # Id od razu, a nie przy zapisie: potrzebuje go wpis w outboxie (``register_account``).
    return UserEntity(
        id=uuid4(),
        email=email.strip().lower(),
        password_hash=await hash_password(password),
        role=role,
    )


async def email_taken(db: AsyncSession, email: str) -> bool:
    """Sprawdza, czy konto o tym adresie (zapisanym małymi literami) już istnieje."""
    return bool(await db.scalar(select(exists().where(UserEntity.email == email))))


async def save_account(db: AsyncSession, user: UserEntity, *related: object) -> bool:
    """Zapisuje nowe konto, powiązane obiekty i zlecenie maila potwierdzającego adres.

    Wszystko w jednej transakcji, więc mail wyjdzie tylko dla założonego konta.

    Returns:
        ``False``, gdy w międzyczasie powstało konto o tym samym adresie (dwa równoległe
        żądania; drugie zatrzymuje ograniczenie ``UNIQUE`` w bazie).
    """
    db.add_all((user, *related))
    enqueue(db, OutboxKind.EMAIL_VERIFICATION, user.id, user.id)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return False
    return True


async def register_account(
    db: AsyncSession, redis: Redis, user: UserEntity, *related: object
) -> None:
    """Zakłada konto, a gdy adres jest zajęty, zleca mail do właściciela konta.

    Wywołujący nie dowiaduje się, co się stało, żeby rejestracja nie zdradzała, które
    adresy mają konto. Hasło jest hashowane w obu przypadkach (``build_user``), więc
    czas odpowiedzi też tego nie pokazuje.
    """
    email = user.email
    if not await email_taken(db, email) and await save_account(db, user, *related):
        return

    if not await account_mail_limit.allow(redis, email):
        return
    owner = await db.scalar(select(UserEntity).where(UserEntity.email == email))
    if owner is None or owner.is_blocked:
        return
    enqueue(db, OutboxKind.ACCOUNT_EXISTS_EMAIL, owner.id, owner.id)
    await db.commit()


async def ensure_password(user: UserEntity, password: str) -> None:
    """Sprawdza aktualne hasło użytkownika, np. przed usunięciem konta.

    Raises:
        HTTPException: 403, gdy hasło się nie zgadza.
    """
    valid, _ = await verify_and_update_password(password, user.password_hash)
    if not valid:
        raise HTTPException(403, "Invalid password!")


async def revoke_tokens(db: AsyncSession, user: UserEntity) -> None:
    """Unieważnia wszystkie tokeny dostępu użytkownika i niewykorzystane linki do resetu hasła.

    Wersja rośnie w samym ``UPDATE``, więc równoległa zmiana hasła nie zostanie nadpisana.
    """
    await db.execute(
        update(UserEntity)
        .where(UserEntity.id == user.id)
        .values(token_version=UserEntity.token_version + 1)
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def delete_user(db: AsyncSession, user: UserEntity) -> None:
    """Usuwa użytkownika z bazy (bez sprawdzania hasła).

    Razem z kontem baza usuwa kaskadowo (``ON DELETE CASCADE``) jego profil kandydata
    albo firmę (z ofertami i aplikacjami na nie), pliki CV (metadane) i aplikacje.
    Usuwamy zapytaniem ``DELETE``, a nie ``db.delete(user)``, żeby ORM nie próbował
    doczytywać powiązanych obiektów (w trybie asynchronicznym to błąd).
    """
    await db.execute(delete(UserEntity).where(UserEntity.id == user.id))
    await db.commit()
