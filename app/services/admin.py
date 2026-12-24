"""Panel admina: konta, zatwierdzanie firm, historia działań i stan zadań w tle.

Każda decyzja jest zapisywana w historii (``admin_actions``) w tej samej transakcji co
zmiana. Skutki w module AI (widoczność ofert i CV) wyrównuje outbox.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.domain import (
    AdminActionEntity,
    AdminActionKind,
    ApplicationEntity,
    CandidateProfileEntity,
    CompanyApprovalStatus,
    CompanyEntity,
    CVFileEntity,
    JobOfferEntity,
    JobOfferStatus,
    OutboxEntity,
    OutboxKind,
    UserEntity,
    UserRole,
)
from app.models.schemas import (
    AdminActionItem,
    AdminActionListParams,
    AdminActionListResponse,
    AdminCompanyItem,
    AdminCompanyListParams,
    AdminCompanyListResponse,
    AdminUserCompany,
    AdminUserItem,
    AdminUserListParams,
    AdminUserListResponse,
    AdminUserResponse,
    OutboxItem,
    OutboxListResponse,
    PageParams,
    UserResponse,
)
from app.resources.constants import OUTBOX_OVERDUE_SECONDS
from app.services.outbox import MAIL_KINDS, enqueue


async def _count(db: AsyncSession, statement) -> int:
    return await db.scalar(select(func.count()).select_from(statement.subquery())) or 0


# --- konta ---


def _users_statement():
    """Konta razem z profilem kandydata albo firmą pracodawcy."""
    return (
        select(UserEntity, CandidateProfileEntity, CompanyEntity)
        .outerjoin(CandidateProfileEntity, CandidateProfileEntity.user_id == UserEntity.id)
        .outerjoin(CompanyEntity, CompanyEntity.owner_user_id == UserEntity.id)
    )


def _user_fields(
    user: UserEntity, profile: CandidateProfileEntity | None, company: CompanyEntity | None
) -> dict[str, Any]:
    return UserResponse.model_validate(user).model_dump() | {
        "is_blocked": user.is_blocked,
        "first_name": profile.first_name if profile else None,
        "last_name": profile.last_name if profile else None,
        "company": AdminUserCompany.model_validate(company) if company else None,
    }


async def list_users(db: AsyncSession, params: AdminUserListParams) -> AdminUserListResponse:
    """Zwraca konta pasujące do filtrów, od najnowszych."""
    statement = _users_statement()
    if params.role is not None:
        statement = statement.where(UserEntity.role == params.role)
    if params.is_blocked is not None:
        statement = statement.where(UserEntity.is_blocked.is_(params.is_blocked))
    if params.search is not None:
        full_name = CandidateProfileEntity.first_name + " " + CandidateProfileEntity.last_name
        columns = (UserEntity.email, full_name, CompanyEntity.name, CompanyEntity.nip)
        statement = statement.where(
            or_(*(column.icontains(params.search, autoescape=True) for column in columns))
        )

    total = await _count(db, statement.with_only_columns(UserEntity.id))
    rows = await db.execute(
        statement.order_by(UserEntity.created_at.desc(), UserEntity.id)
        .limit(params.limit)
        .offset(params.offset)
    )
    return AdminUserListResponse(
        total=total, items=[AdminUserItem(**_user_fields(*row)) for row in rows.all()]
    )


async def get_user(db: AsyncSession, user_id: UUID) -> AdminUserResponse:
    """Zwraca konto z liczbą CV, aplikacji i ofert.

    Raises:
        HTTPException: 404, gdy konta nie ma.
    """
    counts = (
        select(func.count()).where(CVFileEntity.candidate_id == user_id).scalar_subquery(),
        select(func.count()).where(ApplicationEntity.candidate_id == user_id).scalar_subquery(),
        select(func.count())
        .select_from(JobOfferEntity)
        .join(CompanyEntity, CompanyEntity.id == JobOfferEntity.company_id)
        .where(CompanyEntity.owner_user_id == user_id)
        .scalar_subquery(),
    )
    row = (
        await db.execute(_users_statement().add_columns(*counts).where(UserEntity.id == user_id))
    ).first()
    if row is None:
        raise HTTPException(404, "User not found!")
    user, profile, company, cv_count, application_count, offer_count = row
    return AdminUserResponse(
        **_user_fields(user, profile, company),
        cv_count=cv_count,
        application_count=application_count,
        offer_count=offer_count,
    )


async def _enqueue_offers(db: AsyncSession, company_filter) -> None:
    """Zleca wyrównanie w module AI widoczności trwających i zaplanowanych ofert firmy."""
    rows = await db.execute(
        select(JobOfferEntity.id, JobOfferEntity.company_id)
        .join(CompanyEntity, CompanyEntity.id == JobOfferEntity.company_id)
        .where(
            company_filter,
            JobOfferEntity.status == JobOfferStatus.ACTIVE,
            JobOfferEntity.expires_at > datetime.now(UTC),
        )
    )
    for offer_id, company_id in rows.all():
        enqueue(db, OutboxKind.OFFER, offer_id, company_id)


async def set_blocked(
    db: AsyncSession, admin: UserEntity, user_id: UUID, blocked: bool, reason: str | None
) -> AdminUserResponse:
    """Blokuje albo odblokowuje konto.

    Blokada działa od następnego żądania użytkownika. Oferty zablokowanego pracodawcy i CV
    zablokowanego kandydata znikają z wyszukiwarki i dopasowań, a po odblokowaniu wracają.

    Raises:
        HTTPException: 404, gdy konta nie ma, 409, gdy to konto admina albo stan się nie zmienia.
    """
    user = await db.scalar(select(UserEntity).where(UserEntity.id == user_id).with_for_update())
    if user is None:
        raise HTTPException(404, "User not found!")
    if user.role == UserRole.ADMIN:
        # Przejęte konto admina nie może odciąć pozostałych (ani admin sam siebie).
        raise HTTPException(409, "Admin accounts cannot be blocked!")
    if user.is_blocked == blocked:
        raise HTTPException(409, f"User is {'already' if blocked else 'not'} blocked!")

    user.is_blocked = blocked
    if user.role == UserRole.EMPLOYER:
        await _enqueue_offers(db, CompanyEntity.owner_user_id == user.id)
    else:
        active_cv_id = await db.scalar(
            select(CVFileEntity.id).where(
                CVFileEntity.candidate_id == user.id, CVFileEntity.is_active.is_(True)
            )
        )
        if active_cv_id is not None:
            enqueue(db, OutboxKind.CV, active_cv_id, user.id)
    db.add(
        AdminActionEntity(
            action=AdminActionKind.BLOCK_USER if blocked else AdminActionKind.UNBLOCK_USER,
            admin_id=admin.id,
            user_id=user.id,
            reason=reason,
        )
    )
    await db.commit()

    return await get_user(db, user_id)


# --- firmy ---


def _company_item(company: CompanyEntity, owner: UserEntity) -> AdminCompanyItem:
    return AdminCompanyItem(
        id=company.id,
        name=company.name,
        nip=company.nip,
        contact_email=company.contact_email,
        description=company.description,
        approval_status=company.approval_status,
        approval_decided_at=company.approval_decided_at,
        rejection_reason=company.rejection_reason,
        owner_id=owner.id,
        owner_email=owner.email,
        owner_email_verified_at=owner.email_verified_at,
        owner_is_blocked=owner.is_blocked,
        registered_at=owner.created_at,
    )


async def list_companies(
    db: AsyncSession, params: AdminCompanyListParams
) -> AdminCompanyListResponse:
    """Zwraca firmy od najdawniej zarejestrowanych, czyli najdłużej czekające na początku."""
    statement = select(CompanyEntity, UserEntity).join(
        UserEntity, UserEntity.id == CompanyEntity.owner_user_id
    )
    if params.status is not None:
        statement = statement.where(CompanyEntity.approval_status == params.status)

    total = await _count(db, statement.with_only_columns(CompanyEntity.id))
    rows = await db.execute(
        statement.order_by(UserEntity.created_at, CompanyEntity.id)
        .limit(params.limit)
        .offset(params.offset)
    )
    return AdminCompanyListResponse(total=total, items=[_company_item(*row) for row in rows.all()])


async def decide_company(
    db: AsyncSession, admin: UserEntity, company_id: UUID, approved: bool, reason: str | None
) -> AdminCompanyItem:
    """Zatwierdza albo odrzuca firmę i zleca mail do pracodawcy.

    Decyzję można zmienić: odrzucenie zatwierdzonej firmy ukrywa jej oferty, a ponowne
    zatwierdzenie je przywraca.

    Raises:
        HTTPException: 404, gdy firmy nie ma, 409, gdy ma już ten status albo przy
            zatwierdzaniu właściciel nie potwierdził e-maila.
    """
    row = (
        await db.execute(
            select(CompanyEntity, UserEntity)
            .join(UserEntity, UserEntity.id == CompanyEntity.owner_user_id)
            .where(CompanyEntity.id == company_id)
            .with_for_update(of=CompanyEntity)
        )
    ).first()
    if row is None:
        raise HTTPException(404, "Company not found!")
    company, owner = row

    status = CompanyApprovalStatus.APPROVED if approved else CompanyApprovalStatus.REJECTED
    if company.approval_status == status:
        raise HTTPException(409, f"Company is already {status.value}!")
    if approved and owner.email_verified_at is None:
        raise HTTPException(409, "Owner has not verified the email address yet!")

    company.approval_status = status
    company.approval_decided_at = datetime.now(UTC)
    company.rejection_reason = None if approved else reason
    await _enqueue_offers(db, CompanyEntity.id == company.id)
    enqueue(db, OutboxKind.COMPANY_DECISION_EMAIL, owner.id, owner.id)
    db.add(
        AdminActionEntity(
            action=AdminActionKind.APPROVE_COMPANY if approved else AdminActionKind.REJECT_COMPANY,
            admin_id=admin.id,
            user_id=owner.id,
            reason=reason,
            company_name=company.name,
            company_nip=company.nip,
        )
    )
    await db.commit()

    return _company_item(company, owner)


# --- historia i outbox ---


async def list_actions(db: AsyncSession, params: AdminActionListParams) -> AdminActionListResponse:
    """Zwraca historię działań adminów, od najnowszych."""
    admin, target = aliased(UserEntity), aliased(UserEntity)
    statement = (
        select(AdminActionEntity, admin.email, target.email)
        .outerjoin(admin, admin.id == AdminActionEntity.admin_id)
        .outerjoin(target, target.id == AdminActionEntity.user_id)
    )
    if params.action is not None:
        statement = statement.where(AdminActionEntity.action == params.action)
    if params.admin_id is not None:
        statement = statement.where(AdminActionEntity.admin_id == params.admin_id)
    if params.user_id is not None:
        statement = statement.where(AdminActionEntity.user_id == params.user_id)

    total = await _count(db, statement.with_only_columns(AdminActionEntity.id))
    rows = await db.execute(
        statement.order_by(AdminActionEntity.id.desc()).limit(params.limit).offset(params.offset)
    )
    return AdminActionListResponse(
        total=total,
        items=[
            AdminActionItem(
                id=entry.id,
                action=entry.action,
                created_at=entry.created_at,
                admin_id=entry.admin_id,
                admin_email=admin_email,
                user_id=entry.user_id,
                user_email=user_email,
                reason=entry.reason,
                company_name=entry.company_name,
                company_nip=entry.company_nip,
            )
            for entry, admin_email, user_email in rows.all()
        ],
    )


async def list_overdue_outbox(db: AsyncSession, params: PageParams) -> OutboxListResponse:
    """Zwraca zadania w tle, które się nie powiodły albo których nikt nie obsługuje.

    Wpisy czekające na swoją pierwszą próbę nie są zaległe, chyba że powinna się odbyć
    ponad ``OUTBOX_OVERDUE_SECONDS`` temu (pętla nie działa albo nie nadąża).
    """
    overdue = or_(
        OutboxEntity.attempts > 0,
        OutboxEntity.available_at < datetime.now(UTC) - timedelta(seconds=OUTBOX_OVERDUE_SECONDS),
    )
    total, mails = (
        await db.execute(
            select(func.count(), func.count().filter(OutboxEntity.kind.in_(MAIL_KINDS))).where(
                overdue
            )
        )
    ).one()
    rows = await db.scalars(
        select(OutboxEntity)
        .where(overdue)
        .order_by(OutboxEntity.id)
        .limit(params.limit)
        .offset(params.offset)
    )
    return OutboxListResponse(
        total=total,
        mails=mails,
        sync=total - mails,
        items=[OutboxItem.model_validate(entry) for entry in rows.all()],
    )
