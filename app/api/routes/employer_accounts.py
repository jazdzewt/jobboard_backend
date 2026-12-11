"""Endpointy kont pracodawców."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.domain import CompanyEntity, UserRole
from app.models.schemas import EmployerRegisterRequest, UserResponse
from app.rate_limit import register_rate_limit
from app.services.accounts import build_user, commit_new_account

router = APIRouter()


@router.post(
    "/register",
    response_model=UserResponse,
    dependencies=[Depends(register_rate_limit)],
    summary="Założenie konta pracodawcy",
)
async def register_employer(body: EmployerRegisterRequest, db: AsyncSession = Depends(get_db)):
    """Zakłada konto z rolą ``employer`` razem z firmą, w jednej transakcji.

    Raises:
        HTTPException: 409, gdy konto o tym adresie e-mail już istnieje,
            429 po przekroczeniu limitu rejestracji z jednego IP,
            422 przy niepoprawnych danych (np. błędny NIP).
    """
    user = await build_user(db, body.email, body.password, UserRole.EMPLOYER)
    company = CompanyEntity(
        owner=user,
        name=body.company_name,
        contact_email=body.contact_email,
        nip=body.nip,
    )

    await commit_new_account(db, user, company)

    return user
