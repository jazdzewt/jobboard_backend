"""Logowanie i dane zalogowanego użytkownika."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_user
from app.models.domain import UserEntity
from app.models.schemas import LoginRequest, TokenResponse, UserResponse
from app.security.passwords import verify_and_update_password
from app.security.rate_limit import login_rate_limit
from app.security.tokens import create_access_token

router = APIRouter()


@router.post(
    "/login",
    response_model=TokenResponse,
    dependencies=[Depends(login_rate_limit)],
    summary="Logowanie e-mailem i hasłem",
)
async def login(body: LoginRequest, db: AsyncSession = Depends(get_db)):
    """Sprawdza e-mail i hasło i zwraca token dostępu (JWT).

    Token wysyła się potem w nagłówku ``Authorization: Bearer <token>``.

    Zły e-mail i złe hasło dają ten sam błąd 401 i zajmują tyle samo czasu, żeby
    nie dało się sprawdzić, które konta istnieją. Gdy zapisany hash hasła jest
    przestarzały, jest od razu zastępowany nowym.

    Raises:
        HTTPException: 401 przy złym e-mailu lub haśle,
            403, gdy konto jest zablokowane, 422 przy niepoprawnych danych,
            429 po przekroczeniu limitu prób logowania z jednego IP.
    """
    email = body.email.strip().lower()
    user = await db.scalar(select(UserEntity).where(UserEntity.email == email))

    valid, new_hash = await verify_and_update_password(
        body.password, user.password_hash if user else None
    )
    if user is None or not valid:
        raise HTTPException(
            401, "Invalid email or password!", headers={"WWW-Authenticate": "Bearer"}
        )

    # Sprawdzane dopiero po haśle, żeby nie zdradzać, że konto istnieje.
    if user.is_blocked:
        raise HTTPException(403, "Account is blocked!")

    if new_hash is not None:
        user.password_hash = new_hash
        await db.commit()

    return TokenResponse(access_token=create_access_token(user.id))


@router.get("/me", response_model=UserResponse, summary="Dane zalogowanego użytkownika")
async def me(user: UserEntity = Depends(get_current_user)):
    """Zwraca konto, do którego należy token z nagłówka ``Authorization``.

    Raises:
        HTTPException: 401 bez tokenu lub przy nieważnym tokenie 403, gdy konto
            jest zablokowane.
    """
    return user
