"""Wspólna logika zakładania i usuwania kont."""

from fastapi import HTTPException
from sqlalchemy import delete, exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.domain import UserEntity, UserRole
from app.passwords import hash_password, verify_and_update_password


async def build_user(db: AsyncSession, email: str, password: str, role: UserRole) -> UserEntity:
    """Tworzy (jeszcze niezapisanego) użytkownika z zahashowanym hasłem.

    Raises:
        HTTPException: 409, gdy konto o tym adresie e-mail już istnieje.
    """
    email = email.strip().lower()

    if await db.scalar(select(exists().where(UserEntity.email == email))):
        raise HTTPException(409, "Account with this email already exists!")

    return UserEntity(email=email, password_hash=await hash_password(password), role=role)


async def commit_new_account(db: AsyncSession, *entities: object) -> None:
    """Zapisuje nowe konto wraz z powiązanymi obiektami w jednej transakcji.

    Unikalność e-maila sprawdza ``build_user``, ale dwa równoległe żądania mogą
    przejść to sprawdzenie naraz; wtedy drugie zatrzyma się na ograniczeniu
    ``UNIQUE`` w bazie i też dostanie 409.

    Raises:
        HTTPException: 409, gdy w międzyczasie powstało konto o tym samym e-mailu.
    """
    db.add_all(entities)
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


async def delete_user(db: AsyncSession, user: UserEntity) -> None:
    """Usuwa użytkownika z bazy (bez sprawdzania hasła).

    Razem z kontem baza usuwa kaskadowo (``ON DELETE CASCADE``) jego profil kandydata
    albo firmę (z ofertami i aplikacjami na nie), pliki CV (metadane) i aplikacje.
    Usuwamy zapytaniem ``DELETE``, a nie ``db.delete(user)``, żeby ORM nie próbował
    doczytywać powiązanych obiektów (w trybie asynchronicznym to błąd).
    """
    await db.execute(delete(UserEntity).where(UserEntity.id == user.id))
    await db.commit()


async def delete_account(db: AsyncSession, user: UserEntity, password: str) -> None:
    """Usuwa konto zalogowanego użytkownika po potwierdzeniu hasłem (tylko z bazy).

    Dla kandydata trzeba użyć ``app.services.candidates.delete_candidate_account``,
    który usuwa też jego dane z modułu AI i pliki CV.

    Raises:
        HTTPException: 403, gdy hasło się nie zgadza.
    """
    await ensure_password(user, password)
    await delete_user(db, user)
