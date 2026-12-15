"""Endpointy aplikacji kandydata: składanie aplikacji i podgląd własnych."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.validation import validate_text
from app.database import get_db
from app.dependencies import get_blacklist_validator, require_role
from app.models.domain import UserEntity, UserRole
from app.models.schemas import (
    ApplicationCreateRequest,
    CandidateApplicationListResponse,
    CandidateApplicationResponse,
    PageParams,
)
from app.services import applications as application_service
from app.validators.base import InputValidator

router = APIRouter()

_candidate = require_role(UserRole.CANDIDATE)
_verified_candidate = require_role(UserRole.CANDIDATE, verified_email=True)


@router.post("", response_model=CandidateApplicationResponse, summary="Aplikowanie na ofertę")
async def apply(
    body: ApplicationCreateRequest,
    user: UserEntity = Depends(_verified_candidate),
    db: AsyncSession = Depends(get_db),
    blacklist_validator: InputValidator = Depends(get_blacklist_validator),
):
    """Wysyła aplikację z CV i odpowiedziami na pytania pracodawcy.

    Pytania są w ``application_form`` oferty (``GET /api/offers/{offer_id}``). Bez
    ``cv_id`` wysyłane jest aktywne CV.

    Raises:
        HTTPException: 401/403 jak w ``require_role`` (także niepotwierdzony e-mail),
            404, gdy oferty nie ma albo nie jest widoczna lub nie ma takiego CV,
            409, gdy kandydat już aplikował na tę ofertę albo nie ma aktywnego CV,
            422 przy brakujących lub niepoprawnych odpowiedziach albo słowie z blacklisty.
    """
    for value in body.answers.values():
        if isinstance(value, str):
            validate_text(value, blacklist_validator)

    return await application_service.create_application(db, user, body)


@router.get("", response_model=CandidateApplicationListResponse, summary="Własne aplikacje")
async def list_applications(
    params: Annotated[PageParams, Query()],
    user: UserEntity = Depends(_candidate),
    db: AsyncSession = Depends(get_db),
):
    """Zwraca aplikacje kandydata ze statusami, od najnowszych.

    Raises:
        HTTPException: 401/403 jak w ``require_role``.
    """
    return await application_service.list_candidate_applications(db, user, params)


@router.get(
    "/{application_id}", response_model=CandidateApplicationResponse, summary="Własna aplikacja"
)
async def get_application(
    application_id: UUID,
    user: UserEntity = Depends(_candidate),
    db: AsyncSession = Depends(get_db),
):
    """Zwraca aplikację kandydata z wysłanymi odpowiedziami.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy nie ma takiej aplikacji.
    """
    return await application_service.get_candidate_application(db, user, application_id)
