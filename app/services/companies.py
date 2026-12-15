"""Operacje na firmach i kontach pracodawców."""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.models.domain import CompanyEntity, OutboxKind, UserEntity
from app.services.accounts import delete_user, ensure_password
from app.services.outbox import enqueue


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


async def delete_employer_account(db: AsyncSession, user: UserEntity, password: str) -> None:
    """Usuwa konto pracodawcy razem z firmą i jej ofertami.

    Z modułu AI oferty usuwa outbox, z wpisu zatwierdzanego razem z usunięciem konta.
    Szkice ``offer_upload:*`` w Redisie wygasają same, a bez firmy nie da się ich zapisać.

    Raises:
        HTTPException: 403, gdy hasło się nie zgadza.
    """
    await ensure_password(user, password)

    company_id = await db.scalar(
        select(CompanyEntity.id).where(CompanyEntity.owner_user_id == user.id)
    )
    if company_id is not None:
        enqueue(db, OutboxKind.COMPANY, company_id, company_id)

    await delete_user(db, user)
