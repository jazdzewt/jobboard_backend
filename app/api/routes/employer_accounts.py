"""Endpointy kont pracodawców."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.validation import validate_text
from app.database import get_db
from app.dependencies import get_blacklist_validator, require_role
from app.models.domain import CompanyEntity, UserEntity, UserRole
from app.models.schemas import DeleteAccountRequest, EmployerRegisterRequest, UserResponse
from app.rate_limit import delete_account_rate_limit, register_rate_limit
from app.services.accounts import build_user, commit_new_account, delete_account
from app.validators.base import InputValidator

router = APIRouter()


@router.post(
    "/register",
    response_model=UserResponse,
    dependencies=[Depends(register_rate_limit)],
    summary="Założenie konta pracodawcy",
)
async def register_employer_account(
    body: EmployerRegisterRequest,
    db: AsyncSession = Depends(get_db),
    blacklist_validator: InputValidator = Depends(get_blacklist_validator),
):
    """Zakłada konto z rolą ``employer`` razem z firmą, w jednej transakcji.

    Raises:
        HTTPException: 409, gdy konto o tym adresie e-mail już istnieje,
            429 po przekroczeniu limitu rejestracji z jednego IP,
            422 przy niepoprawnych danych (np. błędny NIP) albo słowie z blacklisty
            w nazwie firmy.
    """
    validate_text(body.company_name, blacklist_validator)

    user = await build_user(db, body.email, body.password, UserRole.EMPLOYER)
    company = CompanyEntity(
        owner=user,
        name=body.company_name,
        contact_email=body.contact_email,
        nip=body.nip,
    )

    await commit_new_account(db, user, company)

    return user


@router.delete(
    "/delete",
    dependencies=[Depends(delete_account_rate_limit)],
    summary="Usunięcie własnego konta pracodawcy",
)
async def delete_employer_account(
    body: DeleteAccountRequest,
    user: UserEntity = Depends(require_role(UserRole.EMPLOYER)),
    db: AsyncSession = Depends(get_db),
):
    """Usuwa konto zalogowanego pracodawcy razem z firmą, jej ofertami i aplikacjami na nie.

    Usuwane jest zawsze konto z tokenu (nie da się wskazać innego), a dodatkowo
    trzeba podać aktualne hasło, żeby przejęty token nie wystarczył.

    Raises:
        HTTPException: 401 bez tokenu lub przy nieważnym tokenie, 403 przy złym
            haśle, innej roli lub zablokowanym koncie, 429 po przekroczeniu limitu prób.
    """
    await delete_account(db, user, body.password)

    return "Account successfully deleted!"
