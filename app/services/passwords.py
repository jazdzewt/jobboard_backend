"""Zmiana hasła i reset hasła linkiem z maila.

Każda zmiana hasła zwiększa ``users.token_version``, co unieważnia wszystkie wydane
wcześniej tokeny dostępu i linki do resetu (zob. ``app.security.tokens``).
"""

from html import escape
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.domain import OutboxKind, UserEntity
from app.resources.constants import PASSWORD_RESET_TOKEN_MINUTES
from app.security.passwords import hash_password
from app.security.tokens import create_password_reset_token, decode_password_reset_token
from app.services.accounts import ensure_password
from app.services.outbox import enqueue


async def _set_password(
    db: AsyncSession, user_id: UUID, token_version: int, new_password: str
) -> int | None:
    """Zapisuje nowe hasło, o ile wersja tokenów się nie zmieniła.

    Warunek na wersję jest w samym ``UPDATE``, więc z dwóch równoległych żądań z tym
    samym linkiem uda się tylko jedno.

    Returns:
        Nowa wersja tokenów albo ``None``, gdy konta nie ma lub wersja jest już inna.
    """
    password_hash = await hash_password(new_password)
    new_version = await db.scalar(
        update(UserEntity)
        .where(UserEntity.id == user_id, UserEntity.token_version == token_version)
        .values(password_hash=password_hash, token_version=UserEntity.token_version + 1)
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


async def request_password_reset(db: AsyncSession, email: str) -> None:
    """Zleca wysłanie linku do resetu, jeśli konto istnieje i nie jest zablokowane.

    Mail wysyła w tle outbox i to on tworzy token, więc link nie jest nigdzie zapisany,
    a przy awarii poczty wysyłka jest ponawiana. O braku konta nie informuje.
    """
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
    if data is None or (await _set_password(db, data.user_id, data.version, new_password) is None):
        raise HTTPException(400, "Password reset link is invalid or has expired!")


def password_reset_mail(user: UserEntity) -> dict[str, str]:
    """Wiadomość z jednorazowym linkiem do resetu (argumenty ``MailClient.send``).

    Token jest po ``#``, więc przeglądarka nie wysyła go do serwera frontendu i nie
    trafia do logów. Strona frontendu przekazuje go w ``POST /api/auth/reset-password``;
    samo otwarcie linku nic nie zmienia, bo skanery poczty otwierają linki same.
    """
    token = create_password_reset_token(user.id, user.token_version)
    link = f"{settings.frontend_url.rstrip('/')}/reset-password#token={token}"
    intro = "Otrzymaliśmy prośbę o ustawienie nowego hasła do Twojego konta w JobBoard."
    validity = f"Link jest ważny {PASSWORD_RESET_TOKEN_MINUTES} minut i działa tylko raz."
    ignore = "Jeśli to nie Ty, zignoruj tę wiadomość. Hasło się nie zmieni."
    return {
        "to": user.email,
        "subject": "Ustaw nowe hasło w JobBoard",
        "text": f"{intro}\n\nUstaw nowe hasło: {link}\n\n{validity}\n\n{ignore}\n",
        "html": (
            f"<p>{intro}</p>"
            f'<p><a href="{escape(link)}">Ustaw nowe hasło</a></p>'
            f"<p>{validity}</p><p>{ignore}</p>"
        ),
    }
