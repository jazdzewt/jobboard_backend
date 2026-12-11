"""Endpointy kont kandydatów."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.domain import CandidateProfileEntity, UserRole
from app.models.schemas import CandidateRegisterRequest, UserResponse
from app.rate_limit import register_rate_limit
from app.services.accounts import build_user, commit_new_account

router = APIRouter()


@router.post(
    "/register",
    response_model=UserResponse,
    dependencies=[Depends(register_rate_limit)],
    summary="Założenie konta kandydata",
)
async def register_candidate(body: CandidateRegisterRequest, db: AsyncSession = Depends(get_db)):
    """Zakłada konto z rolą ``candidate`` i tworzy profil kandydata.

    Rola jest ustawiana po stronie serwera, więc tym endpointem nie da się
    założyć konta pracodawcy ani administratora.

    Raises:
        HTTPException: 409, gdy konto o tym adresie e-mail już istnieje,
            429 po przekroczeniu limitu rejestracji z jednego IP,
            422 przy niepoprawnych danych.
    """
    user = await build_user(db, body.email, body.password, UserRole.CANDIDATE)
    profile = CandidateProfileEntity(
        user=user,
        first_name=body.first_name,
        last_name=body.last_name,
    )

    await commit_new_account(db, user, profile)

    return user
