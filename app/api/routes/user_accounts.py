"""Endpointy kont kandydatów: rejestracja, usuwanie konta i profil (imię, nazwisko, miasto)."""

from fastapi import APIRouter, Depends
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.validation import validate_text
from app.database import get_db
from app.dependencies import (
    get_blacklist_validator,
    get_redis,
    require_role,
)
from app.models.domain import CandidateProfileEntity, UserEntity, UserRole
from app.models.schemas import (
    CandidateProfileResponse,
    CandidateProfileUpdateRequest,
    CandidateRegisterRequest,
    DeleteAccountRequest,
)
from app.security.rate_limit import delete_account_rate_limit, register_rate_limit
from app.services.accounts import REGISTRATION_ACCEPTED, build_user, register_account
from app.services.candidates import delete_candidate_account, get_own_profile
from app.validators.base import InputValidator

router = APIRouter()

_candidate = require_role(UserRole.CANDIDATE)


@router.post(
    "/register",
    status_code=202,
    dependencies=[Depends(register_rate_limit)],
    summary="Założenie konta kandydata",
)
async def register_user_account(
    body: CandidateRegisterRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    blacklist_validator: InputValidator = Depends(get_blacklist_validator),
):
    """Zakłada konto z rolą ``candidate`` i tworzy profil kandydata.

    Rola jest ustawiana po stronie serwera, więc tym endpointem nie da się
    założyć konta pracodawcy ani administratora.

    Odpowiedź jest taka sama, gdy konto o tym adresie już istnieje (jego właściciel dostaje
    wtedy mail), żeby nie zdradzać, które adresy mają konto.

    Raises:
        HTTPException: 429 po przekroczeniu limitu rejestracji z jednego IP,
            422 przy niepoprawnych danych albo słowie z blacklisty w imieniu lub nazwisku.
    """
    validate_text(f"{body.first_name} {body.last_name}", blacklist_validator)

    user = await build_user(body.email, body.password, UserRole.CANDIDATE)
    profile = CandidateProfileEntity(
        user=user,
        first_name=body.first_name,
        last_name=body.last_name,
    )

    await register_account(db, redis, user, profile)

    return REGISTRATION_ACCEPTED


@router.delete(
    "/delete",
    dependencies=[Depends(delete_account_rate_limit)],
    summary="Usunięcie własnego konta kandydata",
)
async def delete_user_account(
    body: DeleteAccountRequest,
    user: UserEntity = Depends(_candidate),
    db: AsyncSession = Depends(get_db),
):
    """Usuwa konto zalogowanego kandydata razem ze wszystkimi jego danymi.

    Od razu znikają konto, profil, aplikacje i metadane CV, a w tle CV w module AI
    (z wynikami dopasowań) i pliki CV w magazynie. Usuwane jest zawsze konto z tokenu (nie da się
    wskazać innego), a dodatkowo trzeba podać aktualne hasło, żeby przejęty token
    nie wystarczył.

    Raises:
        HTTPException: 401 bez tokenu lub przy nieważnym tokenie, 403 przy złym
            haśle, innej roli lub zablokowanym koncie, 429 po przekroczeniu limitu prób.
    """
    await delete_candidate_account(db, user, body.password)

    return "Account successfully deleted!"


# --- profil kandydata ---


@router.get("/profile", response_model=CandidateProfileResponse, summary="Własny profil kandydata")
async def get_user_profile(
    user: UserEntity = Depends(_candidate), db: AsyncSession = Depends(get_db)
):
    """Zwraca profil zalogowanego kandydata.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy kandydat nie ma profilu.
    """
    return await get_own_profile(db, user)


@router.patch(
    "/profile", response_model=CandidateProfileResponse, summary="Zmiana własnego profilu kandydata"
)
async def update_user_profile(
    body: CandidateProfileUpdateRequest,
    user: UserEntity = Depends(_candidate),
    db: AsyncSession = Depends(get_db),
    blacklist_validator: InputValidator = Depends(get_blacklist_validator),
):
    """Zmienia podane pola profilu (imię, nazwisko, preferowane miasto); pominięte zostają.

    Imię i nazwisko są sprawdzane z blacklistą słów. Miasto musi być z listy miast
    w Polsce i jest zapisywane w oficjalnej pisowni
    (np. ``"bielsko-biała"`` -> ``"Bielsko-Biała"``).

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy kandydat nie ma profilu,
            422 przy niepoprawnych danych, nieznanym mieście albo słowie z blacklisty.
    """
    changes = body.model_dump(exclude_unset=True)
    for field in ("first_name", "last_name"):
        if changes.get(field):
            validate_text(changes[field], blacklist_validator)

    profile = await get_own_profile(db, user)
    for field, value in changes.items():
        setattr(profile, field, value)
    await db.commit()

    return profile
