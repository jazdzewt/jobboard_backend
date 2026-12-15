"""Wspólna logika zakładania i usuwania kont."""

from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import delete, exists, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.domain import OutboxKind, UserEntity, UserRole
from app.security.passwords import hash_password, verify_and_update_password
from app.services.outbox import enqueue


async def build_user(db: AsyncSession, email: str, password: str, role: UserRole) -> UserEntity:
    """Tworzy (jeszcze niezapisanego) użytkownika z zahashowanym hasłem.

    Raises:
        HTTPException: 409, gdy konto o tym adresie e-mail już istnieje.
    """
    email = email.strip().lower()

    if await db.scalar(select(exists().where(UserEntity.email == email))):
        raise HTTPException(409, "Account with this email already exists!")

    # Id od razu, a nie przy zapisie: potrzebuje go wpis w outboxie (``commit_new_account``).
    return UserEntity(
        id=uuid4(), email=email, password_hash=await hash_password(password), role=role
    )


async def commit_new_account(db: AsyncSession, user: UserEntity, *related: object) -> None:
    """Zapisuje nowe konto, powiązane obiekty i zlecenie maila potwierdzającego adres.

    Wszystko w jednej transakcji, więc mail wyjdzie tylko dla założonego konta.

    Unikalność e-maila sprawdza ``build_user``, ale dwa równoległe żądania mogą
    przejść to sprawdzenie naraz; wtedy drugie zatrzyma się na ograniczeniu
    ``UNIQUE`` w bazie i też dostanie 409.

    Raises:
        HTTPException: 409, gdy w międzyczasie powstało konto o tym samym e-mailu.
    """
    entities = (user, *related)
    db.add_all(entities)
    enqueue(db, OutboxKind.EMAIL_VERIFICATION, user.id, user.id)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Account with this email already exists!")

    for entity in entities:
        await db.refresh(entity)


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
