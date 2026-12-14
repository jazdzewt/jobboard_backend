"""Operacje na kontach i profilach kandydatów."""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.ai_module import AIModuleClient
from app.clients.storage import Storage
from app.models.domain import CandidateProfileEntity, UserEntity
from app.services import cvs as cv_service
from app.services.accounts import delete_user, ensure_password


async def get_own_profile(db: AsyncSession, user: UserEntity) -> CandidateProfileEntity:
    """Zwraca profil zalogowanego kandydata.

    Raises:
        HTTPException: 404, gdy kandydat nie ma profilu.
    """
    profile = await db.scalar(
        select(CandidateProfileEntity).where(CandidateProfileEntity.user_id == user.id)
    )
    if profile is None:
        raise HTTPException(404, "Candidate profile not found!")
    return profile


async def delete_candidate_account(
    db: AsyncSession,
    user: UserEntity,
    password: str,
    ai_module_client: AIModuleClient,
    storage: Storage,
) -> None:
    """Usuwa konto kandydata razem ze wszystkimi jego danymi (RODO, art. 17).

    Kolejność:

    1. Hasło.
    2. CV w module AI (z dopasowaniami). Przed bazą, bo gdy moduł AI nie działa,
       konto zostaje i kandydat może ponowić usunięcie. W odwrotnej kolejności
       dane zostałyby w module AI bez możliwości ponowienia.
    3. Konto w bazie (kaskadowo profil, metadane CV, aplikacje).
    4. Pliki CV w magazynie, także z niezatwierdzonych szkiców. Błąd jest tylko
       logowany, bo konta już nie ma.

    Szkice ``cv_upload:*`` w Redisie zostają do wygaśnięcia (najwyżej godzinę), ale
    bez konta nie da się ich zapisać, a ich pliki usuwa krok 4.

    Raises:
        HTTPException: 403, gdy hasło się nie zgadza, 502/503, gdy moduł AI nie działa
            (wtedy nic nie zostaje usunięte).
    """
    await ensure_password(user, password)
    await cv_service.delete_all_from_ai_module(ai_module_client, user.id)
    await delete_user(db, user)
    await cv_service.delete_all_files(storage, user.id)
