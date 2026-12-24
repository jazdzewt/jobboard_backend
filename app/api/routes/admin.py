"""Endpointy admina: konta, zatwierdzanie firm, historia działań, stan modułów i zadań w tle.

Rolę sprawdza cały router (``dependencies``), więc nowego endpointu nie da się przez
pomyłkę zostawić otwartego. Konto admina zakłada tylko ``scripts/create_admin_account.py``.
"""

import asyncio
import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.ai_module import AIModuleClient, AIServiceError
from app.clients.storage import Storage
from app.database import get_db
from app.dependencies import get_ai_module_client, get_redis, get_storage, require_role
from app.models.domain import UserEntity, UserRole
from app.models.schemas import (
    AdminActionListParams,
    AdminActionListResponse,
    AdminCompanyItem,
    AdminCompanyListParams,
    AdminCompanyListResponse,
    AdminDecisionRequest,
    AdminHealthResponse,
    AdminNoteRequest,
    AdminUserListParams,
    AdminUserListResponse,
    AdminUserResponse,
    OutboxListResponse,
    PageParams,
    ServiceHealth,
)
from app.services import admin as admin_service
from app.services.health import all_ok, check_services

logger = logging.getLogger(__name__)

_admin = require_role(UserRole.ADMIN)

router = APIRouter(dependencies=[Depends(_admin)])


# --- konta ---


@router.get("/users", response_model=AdminUserListResponse, summary="Wszystkie konta")
async def list_users(
    params: Annotated[AdminUserListParams, Query()], db: AsyncSession = Depends(get_db)
):
    """Zwraca konta od najnowszych, z filtrem roli i blokady oraz wyszukiwaniem.

    ``search`` to fragment e-maila, imienia i nazwiska, nazwy firmy albo NIP-u.

    Raises:
        HTTPException: 401/403 jak w ``require_role``.
    """
    return await admin_service.list_users(db, params)


@router.get("/users/{user_id}", response_model=AdminUserResponse, summary="Szczegóły konta")
async def get_user(user_id: UUID, db: AsyncSession = Depends(get_db)):
    """Zwraca konto z liczbą CV, aplikacji i ofert, bez ich treści.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy konta nie ma.
    """
    return await admin_service.get_user(db, user_id)


@router.put("/users/block/{user_id}", response_model=AdminUserResponse, summary="Blokada konta")
async def block_user(
    user_id: UUID,
    body: AdminDecisionRequest,
    admin: UserEntity = Depends(_admin),
    db: AsyncSession = Depends(get_db),
):
    """Blokuje konto: użytkownik od razu traci dostęp, a jego oferty albo CV znikają z serwisu.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy konta nie ma, 409, gdy jest
            już zablokowane albo to konto admina.
    """
    return await admin_service.set_blocked(db, admin, user_id, True, body.reason)


@router.put(
    "/users/unblock/{user_id}", response_model=AdminUserResponse, summary="Odblokowanie konta"
)
async def unblock_user(
    user_id: UUID,
    body: AdminNoteRequest | None = None,
    admin: UserEntity = Depends(_admin),
    db: AsyncSession = Depends(get_db),
):
    """Odblokowuje konto. Jego trwające oferty albo aktywne CV wracają do serwisu.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy konta nie ma, 409, gdy nie
            jest zablokowane.
    """
    return await admin_service.set_blocked(db, admin, user_id, False, body.reason if body else None)


# --- firmy ---


@router.get("/companies", response_model=AdminCompanyListResponse, summary="Firmy do oceny")
async def list_companies(
    params: Annotated[AdminCompanyListParams, Query()], db: AsyncSession = Depends(get_db)
):
    """Zwraca firmy od najdłużej czekających; ``status=pending`` to kolejka do oceny.

    Raises:
        HTTPException: 401/403 jak w ``require_role``.
    """
    return await admin_service.list_companies(db, params)


@router.put(
    "/companies/approve/{company_id}",
    response_model=AdminCompanyItem,
    summary="Zatwierdzenie firmy",
)
async def approve_company(
    company_id: UUID,
    body: AdminNoteRequest | None = None,
    admin: UserEntity = Depends(_admin),
    db: AsyncSession = Depends(get_db),
):
    """Zatwierdza firmę, także odrzuconą wcześniej. Pracodawca dostaje mail.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy firmy nie ma, 409, gdy jest
            już zatwierdzona albo jej właściciel nie potwierdził e-maila.
    """
    return await admin_service.decide_company(
        db, admin, company_id, True, body.reason if body else None
    )


@router.put(
    "/companies/reject/{company_id}", response_model=AdminCompanyItem, summary="Odrzucenie firmy"
)
async def reject_company(
    company_id: UUID,
    body: AdminDecisionRequest,
    admin: UserEntity = Depends(_admin),
    db: AsyncSession = Depends(get_db),
):
    """Odrzuca firmę albo cofa zatwierdzenie; jej oferty znikają z serwisu.

    Powód widzi pracodawca w profilu firmy i w mailu. Konto dalej działa; dostęp odbiera
    dopiero blokada.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy firmy nie ma, 409, gdy jest
            już odrzucona.
    """
    return await admin_service.decide_company(db, admin, company_id, False, body.reason)


# --- historia, stan modułów i zadań w tle ---


@router.get("/actions", response_model=AdminActionListResponse, summary="Historia działań adminów")
async def list_actions(
    params: Annotated[AdminActionListParams, Query()], db: AsyncSession = Depends(get_db)
):
    """Zwraca od najnowszych, kto, kogo i dlaczego zablokował, zatwierdził lub odrzucił.

    Raises:
        HTTPException: 401/403 jak w ``require_role``.
    """
    return await admin_service.list_actions(db, params)


async def _ai_module_health(ai_module_client: AIModuleClient) -> ServiceHealth:
    try:
        checks = await ai_module_client.get_health()
    except AIServiceError:
        logger.exception("AI service health check failed")
        return ServiceHealth(status="unavailable", checks={})
    return ServiceHealth(status="ok" if all_ok(checks) else "error", checks=checks)


@router.get("/health", response_model=AdminHealthResponse, summary="Stan obu modułów")
async def get_health(
    redis: Redis = Depends(get_redis),
    storage: Storage = Depends(get_storage),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
):
    """Zwraca wynik sprawdzenia każdej usługi backendu i modułu AI, zawsze z kodem 200.

    Bez działającej bazy backend nie sprawdzi roli admina, więc ten endpoint też wtedy nie
    zadziała; do monitoringu służy publiczny ``/api/health``.

    Raises:
        HTTPException: 401/403 jak w ``require_role``.
    """
    checks, ai_module = await asyncio.gather(
        check_services(redis, storage), _ai_module_health(ai_module_client)
    )
    backend = ServiceHealth(status="ok" if all_ok(checks) else "error", checks=checks)
    return AdminHealthResponse(
        status="ok" if backend.status == ai_module.status == "ok" else "error",
        backend=backend,
        ai_module=ai_module,
    )


@router.get("/outbox", response_model=OutboxListResponse, summary="Zaległe zadania w tle")
async def list_outbox(params: Annotated[PageParams, Query()], db: AsyncSession = Depends(get_db)):
    """Zwraca niewysłane maile (``mails``) i nieudane synchronizacje (``sync``).

    Synchronizacja to zmiany czekające na wysłanie do modułu AI albo magazynu plików.
    Zadania są ponawiane same; ``last_error`` mówi, dlaczego ostatnia próba się nie udała.

    Raises:
        HTTPException: 401/403 jak w ``require_role``.
    """
    return await admin_service.list_overdue_outbox(db, params)
