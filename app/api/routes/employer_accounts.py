"""Endpointy kont pracodawców: rejestracja, usuwanie konta i profil firmy (dane, opis, logo)."""

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.validation import ensure_no_virus, read_logo, validate_text
from app.database import get_db
from app.dependencies import get_blacklist_validator, get_redis, require_role
from app.models.domain import CompanyEntity, UserEntity, UserRole
from app.models.schemas import (
    CompanyResponse,
    CompanyUpdateRequest,
    DeleteAccountRequest,
    EmployerRegisterRequest,
)
from app.security.rate_limit import (
    delete_account_rate_limit,
    register_rate_limit,
    upload_rate_limit,
)
from app.services.accounts import REGISTRATION_ACCEPTED, build_user, register_account
from app.services.companies import delete_employer_account as delete_employer
from app.services.companies import get_own_company, update_company
from app.validators.base import InputValidator

router = APIRouter()

_employer = require_role(UserRole.EMPLOYER)


@router.post(
    "/register",
    status_code=202,
    dependencies=[Depends(register_rate_limit)],
    summary="Założenie konta pracodawcy",
)
async def register_employer_account(
    body: EmployerRegisterRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    blacklist_validator: InputValidator = Depends(get_blacklist_validator),
):
    """Zakłada konto z rolą ``employer`` razem z firmą, w jednej transakcji.

    Odpowiedź jest taka sama, gdy konto o tym adresie już istnieje (jego właściciel dostaje
    wtedy mail), żeby nie zdradzać, które adresy mają konto.

    Raises:
        HTTPException: 429 po przekroczeniu limitu rejestracji z jednego IP,
            422 przy niepoprawnych danych (np. błędny NIP) albo słowie z blacklisty
            w nazwie firmy.
    """
    validate_text(body.company_name, blacklist_validator)

    user = await build_user(body.email, body.password, UserRole.EMPLOYER)
    company = CompanyEntity(
        owner=user,
        name=body.company_name,
        contact_email=body.contact_email,
        nip=body.nip,
    )

    await register_account(db, redis, user, company)

    return REGISTRATION_ACCEPTED


@router.delete(
    "/delete",
    dependencies=[Depends(delete_account_rate_limit)],
    summary="Usunięcie własnego konta pracodawcy",
)
async def delete_employer_account(
    body: DeleteAccountRequest,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
):
    """Usuwa konto zalogowanego pracodawcy razem z firmą, jej ofertami i aplikacjami na nie.

    Z modułu AI oferty (razem z dopasowaniami) są usuwane w tle. Usuwane jest zawsze konto z tokenu (nie da się wskazać innego),
    a dodatkowo trzeba podać aktualne hasło, żeby przejęty token nie wystarczył.

    Raises:
        HTTPException: 401 bez tokenu lub przy nieważnym tokenie, 403 przy złym
            haśle, innej roli lub zablokowanym koncie, 429 po przekroczeniu limitu prób.
    """
    await delete_employer(db, user, body.password)

    return "Account successfully deleted!"


# --- profil firmy ---


@router.get("/company", response_model=CompanyResponse, summary="Profil własnej firmy")
async def get_company_profile(
    user: UserEntity = Depends(_employer), db: AsyncSession = Depends(get_db)
):
    """Zwraca profil firmy zalogowanego pracodawcy (bez samego logo).

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy pracodawca nie ma firmy.
    """
    return await get_own_company(db, user)


@router.patch("/company", response_model=CompanyResponse, summary="Zmiana profilu własnej firmy")
async def update_company_profile(
    body: CompanyUpdateRequest,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
    blacklist_validator: InputValidator = Depends(get_blacklist_validator),
):
    """Zmienia podane pola profilu firmy; pominięte pola zostają bez zmian.

    Nazwa i opis są sprawdzane z blacklistą słów. Miasto podaje się w ogłoszeniu, nie w firmie.
    Nazwy i NIP-u nie da się zmienić po zatwierdzeniu firmy przez admina. Zmiana profilu
    odrzuconej firmy zgłasza ją do ponownej oceny.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy pracodawca nie ma firmy,
            409 przy zmianie nazwy albo NIP-u zatwierdzonej firmy,
            422 przy niepoprawnych danych albo słowie z blacklisty.
    """
    changes = body.model_dump(exclude_unset=True)
    for field in ("name", "description"):
        if changes.get(field):
            validate_text(changes[field], blacklist_validator)

    return await update_company(db, user, changes)


@router.put(
    "/company/logo",
    response_model=CompanyResponse,
    dependencies=[Depends(upload_rate_limit)],
    summary="Wgranie logo własnej firmy",
)
async def upload_company_logo(
    file: UploadFile,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
):
    """Zapisuje logo firmy (PNG, JPEG albo WebP), zastępując poprzednie.

    Typ pliku jest rozpoznawany po zawartości, a nie po nagłówku od klienta.
    Plik jest skanowany przez ClamAV przed zapisem; gdy antywirus nie działa,
    logo nie jest przyjmowane.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy pracodawca nie ma firmy,
            413 przy za dużym pliku, 415 przy niedozwolonym typie, 422 przy pustym
            pliku albo wykrytym zagrożeniu, 429 po przekroczeniu limitu wgrywania,
            503, gdy antywirus jest niedostępny.
    """
    data, content_type = await read_logo(file)
    await ensure_no_virus(data)

    company = await get_own_company(db, user)
    company.logo = data
    company.logo_content_type = content_type
    await db.commit()

    return company


@router.get(
    "/company/logo",
    response_class=Response,
    responses={200: {"content": {"image/png": {}, "image/jpeg": {}, "image/webp": {}}}},
    summary="Logo własnej firmy",
)
async def get_company_logo(
    user: UserEntity = Depends(_employer), db: AsyncSession = Depends(get_db)
):
    """Zwraca logo firmy jako obrazek.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy nie ma firmy albo logo.
    """
    company = await get_own_company(db, user, with_logo=True)
    if company.logo is None or company.logo_content_type is None:
        raise HTTPException(404, "Logo not found!")

    return Response(
        content=company.logo,
        media_type=company.logo_content_type,
        # nosniff: przeglądarka nie zgaduje typu, więc nie potraktuje pliku jak HTML/skryptu.
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache"},
    )


@router.delete(
    "/company/logo", response_model=CompanyResponse, summary="Usunięcie logo własnej firmy"
)
async def delete_company_logo(
    user: UserEntity = Depends(_employer), db: AsyncSession = Depends(get_db)
):
    """Usuwa logo firmy. Gdy firma nie ma logo, nic się nie dzieje.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy pracodawca nie ma firmy.
    """
    company = await get_own_company(db, user)
    company.logo = None
    company.logo_content_type = None
    await db.commit()

    return company
