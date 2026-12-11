"""Wspólna logika zakładania kont."""

from fastapi import HTTPException
from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.domain import UserEntity, UserRole
from app.security import hash_password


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
