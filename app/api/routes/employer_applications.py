"""Endpointy aplikacji dla pracodawcy: lista, szczegóły, plik CV i zmiana statusu."""

from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.storage import Storage
from app.database import get_db
from app.dependencies import get_storage, require_role
from app.models.domain import UserEntity, UserRole
from app.models.schemas import (
    ApplicationStatusUpdateRequest,
    EmployerApplicationListParams,
    EmployerApplicationListResponse,
    EmployerApplicationResponse,
)
from app.services import applications as application_service
from app.services.companies import get_own_company

router = APIRouter()

_employer = require_role(UserRole.EMPLOYER)


@router.get(
    "/offer/{offer_id}",
    response_model=EmployerApplicationListResponse,
    summary="Aplikacje na własną ofertę",
)
async def list_applications(
    offer_id: UUID,
    params: Annotated[EmployerApplicationListParams, Query()],
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
):
    """Zwraca aplikacje na ofertę, od najlepiej dopasowanych, i ich liczbę (``total``).

    Kandydaci niespełniający wymagań (``meets_requirements = false``) są po wszystkich
    spełniających. Wynik (``match_score``) jest liczony w tle po aplikowaniu; aplikacje
    bez wyniku są na końcu.

    Działa też dla ofert wygasłych i zamkniętych. Sama lista nie zmienia statusów.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy albo takiej
            oferty w firmie.
    """
    company = await get_own_company(db, user)
    return await application_service.list_offer_applications(db, company, offer_id, params)


@router.get(
    "/{application_id}",
    response_model=EmployerApplicationResponse,
    summary="Szczegóły aplikacji (oznacza ją jako przeglądaną)",
)
async def open_application(
    application_id: UUID,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
):
    """Zwraca dane kandydata, odpowiedzi i uzasadnienie dopasowania (``match``).

    Status ``submitted`` zmienia się przy tym na ``in_review``.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy albo takiej
            aplikacji na jej oferty.
    """
    company = await get_own_company(db, user)
    return await application_service.open_application(db, company, application_id)


@router.get(
    "/{application_id}/cv",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
    summary="Plik CV z aplikacji",
)
async def download_cv(
    application_id: UUID,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
    storage: Storage = Depends(get_storage),
):
    """Zwraca PDF wysłany z aplikacją. Nie zmienia statusu.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy, takiej
            aplikacji albo pliku, 503, gdy magazyn plików jest niedostępny.
    """
    company = await get_own_company(db, user)
    data, filename = await application_service.get_application_cv(
        db, company, application_id, storage
    )
    # Nazwa pochodzi od kandydata i może mieć polskie znaki, więc jest zakodowana (RFC 5987).
    encoded_filename = quote(filename, safe="")
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_filename}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.put(
    "/{application_id}/status",
    response_model=EmployerApplicationResponse,
    summary="Zmiana statusu aplikacji",
)
async def change_status(
    application_id: UUID,
    body: ApplicationStatusUpdateRequest,
    user: UserEntity = Depends(_employer),
    db: AsyncSession = Depends(get_db),
):
    """Ustawia status ``in_review``, ``accepted`` albo ``rejected``; decyzję można zmienić.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy brak firmy albo takiej
            aplikacji na jej oferty, 422 przy innym statusie.
    """
    company = await get_own_company(db, user)
    return await application_service.change_application_status(
        db, company, application_id, body.status
    )
