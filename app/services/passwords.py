"""Zmiana hasła i reset hasła linkiem z maila.

Każda zmiana hasła zwiększa ``users.token_version``, co unieważnia wszystkie wydane
wcześniej tokeny dostępu i linki do resetu (zob. ``app.security.tokens``).
"""

from typing import Any
from uuid import UUID

from fastapi import HTTPException
from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.domain import OutboxKind, UserEntity
from app.security.passwords import hash_password
from app.security.rate_limit import account_mail_limit
from app.security.tokens import decode_password_reset_token
from app.services.accounts import ensure_password
from app.services.outbox import enqueue


async def _set_password(
    db: AsyncSession,
    user_id: UUID,
    token_version: int,
    new_password: str,
    *,
    verify_email: bool = False,
) -> int | None:
    """Zapisuje nowe hasło, o ile wersja tokenów się nie zmieniła.

    Warunek na wersję jest w samym ``UPDATE``, więc z dwóch równoległych żądań z tym
    samym linkiem uda się tylko jedno.

    Args:
        verify_email: Czy przy okazji potwierdzić adres e-mail.

    Returns:
        Nowa wersja tokenów albo ``None``, gdy konta nie ma lub wersja jest już inna.
    """
    values: dict[str, Any] = {
        "password_hash": await hash_password(new_password),
        "token_version": UserEntity.token_version + 1,
    }
    if verify_email:
        values["email_verified_at"] = func.coalesce(UserEntity.email_verified_at, func.now())

    new_version = await db.scalar(
        update(UserEntity)
        .where(UserEntity.id == user_id, UserEntity.token_version == token_version)
        .values(values)
        .returning(UserEntity.token_version)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    return new_version


async def change_password(
    db: AsyncSession, user: UserEntity, current_password: str, new_password: str
) -> int:
    """Zmienia hasło zalogowanego użytkownika po sprawdzeniu obecnego.

    Returns:
        Nowa wersja tokenów, do wydania świeżego tokenu dostępu.

    Raises:
        HTTPException: 403, gdy obecne hasło się nie zgadza, 422, gdy nowe jest takie
            samo, 409, gdy hasło zostało w tym samym czasie zmienione innym żądaniem.
    """
    await ensure_password(user, current_password)
    if new_password == current_password:
        raise HTTPException(422, "New password must be different from the current one!")

    new_version = await _set_password(db, user.id, user.token_version, new_password)
    if new_version is None:
        raise HTTPException(409, "Password has just been changed, log in again!")
    return new_version


async def request_password_reset(db: AsyncSession, redis: Redis, email: str) -> None:
    """Zleca wysłanie linku do resetu, jeśli konto istnieje i nie jest zablokowane.

    Mail wysyła w tle outbox i to on tworzy token, więc link nie jest nigdzie zapisany,
    a przy awarii poczty wysyłka jest ponawiana. O braku konta i o
    przekroczonym limicie maili na adres nie informuje.
    """
    if not await account_mail_limit.allow(redis, email):
        return
    user = await db.scalar(select(UserEntity).where(UserEntity.email == email.strip().lower()))
    if user is None or user.is_blocked:
        return
    enqueue(db, OutboxKind.PASSWORD_RESET_EMAIL, user.id, user.id)
    await db.commit()


async def reset_password(db: AsyncSession, token: str, new_password: str) -> None:
    """Ustawia nowe hasło na podstawie tokenu z maila; token działa tylko raz.

    Raises:
        HTTPException: 400, gdy link jest niepoprawny, wygasł albo był już użyty.
    """
    data = decode_password_reset_token(token)
    new_version = None
    if data is not None:
        # Link przyszedł na adres konta, więc jego użycie potwierdza też ten adres.
        new_version = await _set_password(
            db, data.user_id, data.version, new_password, verify_email=True
        )
    if new_version is None:
        raise HTTPException(400, "Password reset link is invalid or has expired!")
