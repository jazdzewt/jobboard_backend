"""Potwierdzanie adresu e-mail linkiem z maila.

Pierwszy mail zleca rejestracja (``app.services.accounts.commit_new_account``). Czego
nie może niepotwierdzony użytkownik, określa ``require_role(..., verified_email=True)``.
"""

from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.domain import OutboxKind, UserEntity
from app.security.tokens import decode_email_verification_token
from app.services.outbox import enqueue


async def verify_email(db: AsyncSession, token: str) -> None:
    """Potwierdza adres na podstawie tokenu z maila. Ponowne użycie niczego nie zmienia.

    Adres z tokenu musi być nadal adresem konta, więc link wysłany na stary adres nie
    potwierdzi nowego.

    Raises:
        HTTPException: 400, gdy link jest niepoprawny, wygasł albo dotyczy innego adresu.
    """
    data = decode_email_verification_token(token)
    user = None
    if data is not None:
        user_id, email = data
        user = await db.scalar(
            select(UserEntity).where(UserEntity.id == user_id, UserEntity.email == email)
        )
    if user is None:
        raise HTTPException(400, "Email verification link is invalid or has expired!")

    if user.email_verified_at is None:
        user.email_verified_at = datetime.now(UTC)
        await db.commit()


async def resend_verification(db: AsyncSession, user: UserEntity) -> None:
    """Zleca ponowne wysłanie linku potwierdzającego.

    Raises:
        HTTPException: 409, gdy adres jest już potwierdzony.
    """
    if user.email_verified_at is not None:
        raise HTTPException(409, "Email address is already verified!")
    enqueue(db, OutboxKind.EMAIL_VERIFICATION, user.id, user.id)
    await db.commit()
