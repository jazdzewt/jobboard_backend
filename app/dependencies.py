"""Zależności FastAPI: zasoby z ``lifespan`` (``app.state``) i zalogowany użytkownik."""

from collections.abc import Awaitable, Callable

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.ai_module import AIModuleClient
from app.clients.storage import Storage
from app.database import get_db
from app.models.domain import UserEntity, UserRole
from app.security.tokens import decode_access_token
from app.validators.base import InputValidator

# Odczytuje token z nagłówka ``Authorization: Bearer <token>``. ``auto_error=False``:
# brak nagłówka obsługujemy sami, żeby zawsze zwracać 401 z ``WWW-Authenticate``.
# Dzięki temu w Swaggerze jest przycisk "Authorize", do którego wkleja się token.
_bearer_scheme = HTTPBearer(auto_error=False)

_INVALID_TOKEN = HTTPException(
    401, "Invalid or expired token!", headers={"WWW-Authenticate": "Bearer"}
)


def get_redis(request: Request) -> Redis:
    """Klient Redisa (liczniki limitera żądań, szkice CV), utworzony przy starcie aplikacji."""
    return request.app.state.redis


def get_storage(request: Request) -> Storage:
    """Klient magazynu plików (SeaweedFS), utworzony przy starcie aplikacji."""
    return request.app.state.storage


def get_ai_module_client(request: Request) -> AIModuleClient:
    """Klient HTTP modułu AI, utworzony przy starcie aplikacji."""
    return request.app.state.ai_module_client


def get_blacklist_validator(request: Request) -> InputValidator:
    """Walidator z listą zakazanych słów, wczytaną przy starcie aplikacji."""
    return request.app.state.blacklist_validator


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> UserEntity:
    """Zwraca zalogowanego użytkownika na podstawie tokenu z nagłówka.

    Użytkownik jest wczytywany z bazy przy każdym żądaniu, więc zablokowanie
    lub usunięcie konta i zmiana hasła działają od razu, a nie dopiero po wygaśnięciu tokenu.

    Raises:
        HTTPException: 401 przy braku, wygaśnięciu lub złym tokenie, po zmianie hasła
            albo gdy konta już nie ma, 403 gdy konto jest zablokowane.
    """
    if credentials is None:
        raise _INVALID_TOKEN

    token = decode_access_token(credentials.credentials)
    if token is None:
        raise _INVALID_TOKEN

    user = await db.get(UserEntity, token.user_id)
    if user is None or user.token_version != token.version:
        raise _INVALID_TOKEN
    if user.is_blocked:
        raise HTTPException(403, "Account is blocked!")

    return user


def require_role(
    *roles: UserRole, verified_email: bool = False
) -> Callable[..., Awaitable[UserEntity]]:
    """Zależność wpuszczająca tylko użytkowników z jedną z podanych ról.

    Przykład: ``user: UserEntity = Depends(require_role(UserRole.ADMIN))``.

    Args:
        verified_email: Czy wymagać też potwierdzonego adresu e-mail.

    Raises:
        HTTPException: 401 jak w ``get_current_user``, 403 przy innej roli albo
            niepotwierdzonym adresie.
    """

    async def dependency(user: UserEntity = Depends(get_current_user)) -> UserEntity:
        if user.role not in roles:
            raise HTTPException(403, "Insufficient permissions!")
        if verified_email and user.email_verified_at is None:
            raise HTTPException(403, "Email address is not verified!")
        return user

    return dependency
