"""Operacje bazodanowe na profilach kandydatów."""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.domain import CandidateProfileEntity, UserEntity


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
