"""Operacje na kontach i profilach kandydatów."""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.domain import CandidateProfileEntity, OutboxKind, UserEntity
from app.services.accounts import delete_user, ensure_password
from app.services.outbox import enqueue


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


async def delete_candidate_account(db: AsyncSession, user: UserEntity, password: str) -> None:
    """Usuwa konto kandydata razem ze wszystkimi jego danymi (RODO, art. 17).

    Z bazy od razu znikają konto, profil, metadane CV i aplikacje. CV w module AI
    (z dopasowaniami) i pliki w magazynie, także z niezatwierdzonych szkiców, usuwa
    outbox, z wpisu zatwierdzanego razem z usunięciem konta i ponawianego do skutku.

    Szkice ``cv_upload:*`` w Redisie zostają do wygaśnięcia (najwyżej godzinę), ale
    bez konta nie da się ich zapisać.

    Raises:
        HTTPException: 403, gdy hasło się nie zgadza.
    """
    await ensure_password(user, password)
    enqueue(db, OutboxKind.CANDIDATE, user.id, user.id)
    await delete_user(db, user)
