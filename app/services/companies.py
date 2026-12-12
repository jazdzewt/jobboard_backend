"""Operacje bazodanowe na firmach pracodawców."""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.models.domain import CompanyEntity, UserEntity


async def get_own_company(
    db: AsyncSession, user: UserEntity, with_logo: bool = False
) -> CompanyEntity:
    """Zwraca firmę zalogowanego pracodawcy.

    Args:
        with_logo: Czy od razu wczytać kolumnę ``logo`` (domyślnie ładowaną leniwie).

    Raises:
        HTTPException: 404, gdy pracodawca nie ma firmy.
    """
    statement = select(CompanyEntity).where(CompanyEntity.owner_user_id == user.id)
    if with_logo:
        statement = statement.options(undefer(CompanyEntity.logo))

    company = await db.scalar(statement)
    if company is None:
        raise HTTPException(404, "Company not found!")
    return company
