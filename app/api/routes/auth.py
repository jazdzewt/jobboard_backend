"""Logowanie, hasła, potwierdzanie e-maila i dane zalogowanego użytkownika."""

from fastapi import APIRouter, Depends, HTTPException
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_user, get_redis
from app.models.domain import UserEntity
from app.models.schemas import (
    ForgotPasswordRequest,
    LoginRequest,
    PasswordChangeRequest,
    ResetPasswordRequest,
    TokenResponse,
    UserResponse,
    VerifyEmailRequest,
)
from app.security.passwords import verify_and_update_password
from app.security.rate_limit import (
    change_password_rate_limit,
    forgot_password_rate_limit,
    login_account_limit,
    login_rate_limit,
    resend_verification_rate_limit,
)
from app.security.tokens import create_access_token
from app.services import email_verification as verification_service
from app.services import passwords as password_service
from app.services.accounts import revoke_tokens

router = APIRouter()


@router.post(
    "/login",
    response_model=TokenResponse,
    dependencies=[Depends(login_rate_limit)],
    summary="Logowanie e-mailem i hasłem",
)
async def login(
    body: LoginRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    """Sprawdza e-mail i hasło i zwraca token dostępu (JWT).

    Token wysyła się potem w nagłówku ``Authorization: Bearer <token>``.

    Zły e-mail i złe hasło dają ten sam błąd 401 i zajmują tyle samo czasu, żeby
    nie dało się sprawdzić, które konta istnieją. Gdy zapisany hash hasła jest
    przestarzały, jest od razu zastępowany nowym.

    Raises:
        HTTPException: 401 przy złym e-mailu lub haśle,
            403, gdy konto jest zablokowane, 422 przy niepoprawnych danych,
            429 po przekroczeniu limitu prób logowania z jednego IP albo na jedno konto.
    """
    email = body.email.strip().lower()
    await login_account_limit.check(redis, email)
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

    await login_account_limit.reset(redis, email)

    if new_hash is not None:
        user.password_hash = new_hash
        await db.commit()

    return TokenResponse(access_token=create_access_token(user.id, user.token_version))


@router.get("/me", response_model=UserResponse, summary="Dane zalogowanego użytkownika")
async def me(user: UserEntity = Depends(get_current_user)):
    """Zwraca konto, do którego należy token z nagłówka ``Authorization``.

    Raises:
        HTTPException: 401 bez tokenu lub przy nieważnym tokenie 403, gdy konto
            jest zablokowane.
    """
    return user


@router.post("/logout-all", summary="Wylogowanie ze wszystkich urządzeń")
async def logout_all(
    user: UserEntity = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Unieważnia wszystkie wydane tokeny użytkownika, także ten z tego żądania.

    Tokeny mają wspólną wersję na całe konto, więc nie da się tak wylogować jednego
    urządzenia.

    Raises:
        HTTPException: 401 bez tokenu lub przy nieważnym tokenie, 403, gdy konto jest
            zablokowane.
    """
    await revoke_tokens(db, user)
    return "Logged out from all devices!"


@router.put(
    "/password",
    response_model=TokenResponse,
    dependencies=[Depends(change_password_rate_limit)],
    summary="Zmiana własnego hasła",
)
async def change_password(
    body: PasswordChangeRequest,
    user: UserEntity = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Zmienia hasło i zwraca nowy token; wszystkie poprzednie przestają działać.

    Trzeba podać obecne hasło, żeby przejęty token nie wystarczył do przejęcia konta.

    Raises:
        HTTPException: 401 bez tokenu lub przy nieważnym tokenie, 403 przy złym obecnym
            haśle lub zablokowanym koncie, 409, gdy hasło zmieniło właśnie inne żądanie,
            422, gdy nowe hasło jest niepoprawne albo takie samo, 429 po przekroczeniu
            limitu prób.
    """
    version = await password_service.change_password(
        db, user, body.current_password, body.new_password
    )
    return TokenResponse(access_token=create_access_token(user.id, version))


@router.post(
    "/forgot-password",
    status_code=202,
    dependencies=[Depends(forgot_password_rate_limit)],
    summary="Prośba o link do resetu hasła",
)
async def forgot_password(
    body: ForgotPasswordRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    """Wysyła w tle mail z jednorazowym linkiem do ustawienia nowego hasła.

    Odpowiedź jest zawsze taka sama, żeby nie zdradzać, czy konto istnieje. Na jeden adres
    wychodzi najwyżej ``ACCOUNT_MAIL_RATE_LIMIT`` maili na godzinę, nadmiarowe są pomijane.

    Raises:
        HTTPException: 422 przy niepoprawnym e-mailu, 429 po przekroczeniu limitu próśb.
    """
    await password_service.request_password_reset(db, redis, body.email)
    return "If the account exists, a password reset link has been sent!"


@router.post("/reset-password", summary="Ustawienie nowego hasła linkiem z maila")
async def reset_password(body: ResetPasswordRequest, db: AsyncSession = Depends(get_db)):
    """Ustawia nowe hasło i wylogowuje użytkownika ze wszystkich urządzeń.

    Przy okazji potwierdza adres e-mail, bo link przyszedł właśnie na niego.

    ``token`` to część linku z maila po ``#token=``. Potem trzeba się zalogować.

    Raises:
        HTTPException: 400, gdy link jest niepoprawny, wygasł albo był już użyty,
            422 przy niepoprawnym nowym haśle.
    """
    await password_service.reset_password(db, body.token, body.new_password)
    return "Password successfully changed!"


@router.post("/verify-email", summary="Potwierdzenie adresu e-mail linkiem z maila")
async def verify_email(body: VerifyEmailRequest, db: AsyncSession = Depends(get_db)):
    """Potwierdza adres e-mail; logowanie nie jest potrzebne.

    ``token`` to część linku z maila po ``#token=``. Ponowne użycie niczego nie psuje.

    Raises:
        HTTPException: 400, gdy link jest niepoprawny, wygasł albo dotyczy innego adresu.
    """
    await verification_service.verify_email(db, body.token)
    return "Email address successfully verified!"


@router.post(
    "/resend-verification",
    status_code=202,
    dependencies=[Depends(resend_verification_rate_limit)],
    summary="Ponowne wysłanie linku potwierdzającego e-mail",
)
async def resend_verification(
    user: UserEntity = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Wysyła w tle nowy link na adres zalogowanego użytkownika.

    Raises:
        HTTPException: 401 bez tokenu lub przy nieważnym tokenie, 403, gdy konto jest
            zablokowane, 409, gdy adres jest już potwierdzony, 429 po przekroczeniu limitu.
    """
    await verification_service.resend_verification(db, user)
    return "Verification link has been sent!"
