"""Operacje na firmach i kontach pracodawców."""

from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.models.domain import CompanyApprovalStatus, CompanyEntity, OutboxKind, UserEntity
from app.services.accounts import delete_user, ensure_password
from app.services.outbox import enqueue


def public_company_ids() -> Select[tuple[UUID]]:
    """Podzapytanie: firmy, których oferty mogą widzieć kandydaci.

    Zatwierdzone przez admina i takie, których właściciel nie jest zablokowany.
    """
    return (
        select(CompanyEntity.id)
        .join(UserEntity, UserEntity.id == CompanyEntity.owner_user_id)
        .where(
            CompanyEntity.approval_status == CompanyApprovalStatus.APPROVED,
            UserEntity.is_blocked.is_(False),
        )
    )


async def get_own_company(
    db: AsyncSession, user: UserEntity, *, with_logo: bool = False, lock: bool = False
) -> CompanyEntity:
    """Zwraca firmę zalogowanego pracodawcy.

    Args:
        with_logo: Czy od razu wczytać kolumnę ``logo`` (domyślnie ładowaną leniwie).
        lock: Czy zablokować wiersz do końca transakcji.

    Raises:
        HTTPException: 404, gdy pracodawca nie ma firmy.
    """
    statement = select(CompanyEntity).where(CompanyEntity.owner_user_id == user.id)
    if with_logo:
        statement = statement.options(undefer(CompanyEntity.logo))
    if lock:
        statement = statement.with_for_update()

    company = await db.scalar(statement)
    if company is None:
        raise HTTPException(404, "Company not found!")
    return company


async def get_approved_company(db: AsyncSession, user: UserEntity) -> CompanyEntity:
    """Zwraca firmę pracodawcy, o ile zatwierdził ją admin.

    Raises:
        HTTPException: 404, gdy pracodawca nie ma firmy, 403, gdy nie jest zatwierdzona.
    """
    company = await get_own_company(db, user)
    if company.approval_status != CompanyApprovalStatus.APPROVED:
        raise HTTPException(403, "Company is not approved!")
    return company


async def update_company(
    db: AsyncSession, user: UserEntity, changes: dict[str, Any]
) -> CompanyEntity:
    """Zmienia podane pola profilu firmy.

    Nazwa i NIP to dane, które sprawdził admin, więc po zatwierdzeniu są zamrożone: inaczej
    zatwierdzona firma mogłaby zmienić nazwę na cudzą. Zmiana profilu odrzuconej firmy
    zgłasza ją do ponownej oceny.

    Wiersz jest blokowany, żeby zmiana nie minęła się z decyzją admina.

    Raises:
        HTTPException: 404, gdy pracodawca nie ma firmy, 409 przy zmianie nazwy albo
            NIP-u zatwierdzonej firmy.
    """
    company = await get_own_company(db, user, lock=True)

    if company.approval_status == CompanyApprovalStatus.APPROVED and any(
        field in changes and changes[field] != getattr(company, field) for field in ("name", "nip")
    ):
        await db.rollback()
        raise HTTPException(409, "Company name and NIP cannot be changed after approval!")

    for field, value in changes.items():
        setattr(company, field, value)
    if changes and company.approval_status == CompanyApprovalStatus.REJECTED:
        company.approval_status = CompanyApprovalStatus.PENDING
        company.approval_decided_at = None
        company.rejection_reason = None
    await db.commit()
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
