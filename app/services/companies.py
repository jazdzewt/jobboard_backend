"""Operacje na firmach i kontach pracodawców."""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.clients.ai_module import AIModuleClient
from app.models.domain import CompanyEntity, UserEntity
from app.services import offers as offer_service
from app.services.accounts import delete_user, ensure_password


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


async def delete_employer_account(
    db: AsyncSession, user: UserEntity, password: str, ai_module_client: AIModuleClient
) -> None:
    """Usuwa konto pracodawcy razem z firmą i jej ofertami (także z modułu AI).

    Oferty są usuwane z modułu AI przed bazą, bo gdy moduł AI nie działa, konto
    zostaje i pracodawca może ponowić usunięcie. W odwrotnej kolejności oferty
    zostałyby w module AI bez możliwości ponowienia. Szkice ``offer_upload:*``
    w Redisie wygasają same, a bez firmy nie da się ich zapisać.

    Raises:
        HTTPException: 403, gdy hasło się nie zgadza, 502/503, gdy moduł AI nie działa
            (wtedy nic nie zostaje usunięte).
    """
    await ensure_password(user, password)

    company_id = await db.scalar(
        select(CompanyEntity.id).where(CompanyEntity.owner_user_id == user.id)
    )
    if company_id is not None:
        await offer_service.delete_all_from_ai_module(ai_module_client, company_id)

    await delete_user(db, user)
