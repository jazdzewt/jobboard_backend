"""Endpointy kont kandydatów."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.validation import validate_text
from app.database import get_db
from app.dependencies import get_blacklist_validator, require_role
from app.models.domain import CandidateProfileEntity, UserEntity, UserRole
from app.models.schemas import CandidateRegisterRequest, DeleteAccountRequest, UserResponse
from app.rate_limit import delete_account_rate_limit, register_rate_limit
from app.services.accounts import build_user, commit_new_account, delete_account
from app.validators.base import InputValidator

router = APIRouter()


@router.post(
    "/register",
    response_model=UserResponse,
    dependencies=[Depends(register_rate_limit)],
    summary="Założenie konta kandydata",
)
async def register_user_account(
    body: CandidateRegisterRequest,
    db: AsyncSession = Depends(get_db),
    blacklist_validator: InputValidator = Depends(get_blacklist_validator),
):
    """Zakłada konto z rolą ``candidate`` i tworzy profil kandydata.

    Rola jest ustawiana po stronie serwera, więc tym endpointem nie da się
    założyć konta pracodawcy ani administratora.

    Raises:
        HTTPException: 409, gdy konto o tym adresie e-mail już istnieje,
            429 po przekroczeniu limitu rejestracji z jednego IP,
            422 przy niepoprawnych danych albo słowie z blacklisty w imieniu lub nazwisku.
    """
    validate_text(f"{body.first_name} {body.last_name}", blacklist_validator)

    user = await build_user(db, body.email, body.password, UserRole.CANDIDATE)
    profile = CandidateProfileEntity(
        user=user,
        first_name=body.first_name,
        last_name=body.last_name,
    )

    await commit_new_account(db, user, profile)

    return user


@router.delete(
    "/delete",
    dependencies=[Depends(delete_account_rate_limit)],
    summary="Usunięcie własnego konta kandydata",
)
async def delete_user_account(
    body: DeleteAccountRequest,
    user: UserEntity = Depends(require_role(UserRole.CANDIDATE)),
    db: AsyncSession = Depends(get_db),
):
    """Usuwa konto zalogowanego kandydata razem z profilem, plikami CV (metadanymi) i aplikacjami.

    Usuwane jest zawsze konto z tokenu (nie da się wskazać innego), a dodatkowo
    trzeba podać aktualne hasło, żeby przejęty token nie wystarczył.

    Raises:
        HTTPException: 401 bez tokenu lub przy nieważnym tokenie, 403 przy złym
            haśle, innej roli lub zablokowanym koncie, 429 po przekroczeniu limitu prób.
    """
    await delete_account(db, user, body.password)

    return "Account successfully deleted!"
