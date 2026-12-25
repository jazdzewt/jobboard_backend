"""Endpointy CV kandydata: lista własnych CV, wgranie PDF do szkicu atrybutów, zapis, edycja atrybutów i usuwanie CV."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.validation import ensure_no_virus, read_cv_pdf
from app.clients.ai_module import AIModuleClient
from app.clients.storage import Storage
from app.database import get_db
from app.dependencies import get_ai_module_client, get_redis, get_storage, require_role
from app.models.domain import UserEntity, UserRole
from app.models.schemas import (
    CVAttributesResponse,
    CVAttributesUpdateRequest,
    CVDraftResponse,
    CVFileListResponse,
    CVFileResponse,
    CVSaveRequest,
    PageParams,
    SaveStatusResponse,
)
from app.security.rate_limit import ai_module_rate_limit
from app.services import cvs as cv_service

router = APIRouter()

_candidate = require_role(UserRole.CANDIDATE)
_verified_candidate = require_role(UserRole.CANDIDATE, verified_email=True)


@router.get("", response_model=CVFileListResponse, summary="Własne CV")
async def list_cvs(
    params: Annotated[PageParams, Query()],
    user: UserEntity = Depends(_candidate),
    db: AsyncSession = Depends(get_db),
):
    """Zwraca CV kandydata (metadane plików): najpierw aktywne, potem od najnowszych.

    Atrybuty danego CV są w ``/attributes/{cv_id}``.

    Raises:
        HTTPException: 401/403 jak w ``require_role``.
    """
    return await cv_service.list_cvs(db, user, params)


@router.post(
    "/process",
    response_model=CVDraftResponse,
    dependencies=[Depends(ai_module_rate_limit)],
    summary="Wgranie CV (PDF) i propozycja atrybutów",
)
async def process_cv(
    file: UploadFile,
    consent: bool = Form(
        description="Zgoda na przetwarzanie danych z CV (art. 22¹a Kodeksu pracy)."
    ),
    user: UserEntity = Depends(_verified_candidate),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
    storage: Storage = Depends(get_storage),
    redis: Redis = Depends(get_redis),
):
    """Skanuje PDF antywirusem, wysyła go do modułu AI i zwraca szkic atrybutów.

    Kandydat sprawdza i poprawia atrybuty (kategorie, skille, doświadczenie),
    a potem zatwierdza je w ``POST /api/cvs/save`` z otrzymanym ``file_uuid``
    w ciągu godziny. Do tego czasu CV nie jest zapisane.

    Raises:
        HTTPException: 401/403 jak w ``require_role`` (także niepotwierdzony e-mail),
            413 przy za dużym pliku,
            415, gdy to nie PDF, 422 bez zgody, przy pustym pliku, wykrytym
            zagrożeniu albo niedozwolonej treści, 429 po przekroczeniu limitu
            żądań do modułu AI, 502/503, gdy moduł AI, antywirus, magazyn albo Redis
            nie działa.
    """
    if not consent:
        raise HTTPException(422, "Consent to processing CV data is required!")

    data = await read_cv_pdf(file)
    await ensure_no_virus(data)

    return await cv_service.process_cv(
        db, user, data, cv_service.clean_filename(file.filename), ai_module_client, storage, redis
    )


@router.post(
    "/save",
    response_model=CVFileResponse,
    dependencies=[Depends(ai_module_rate_limit)],
    summary="Zapis CV z zatwierdzonymi atrybutami",
)
async def save_cv(
    body: CVSaveRequest,
    user: UserEntity = Depends(_verified_candidate),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
    redis: Redis = Depends(get_redis),
):
    """Zapisuje CV ze szkicu z ``/process`` z atrybutami zatwierdzonymi przez kandydata.

    Nowe CV staje się aktywnym CV kandydata (poprzednie jest dezaktywowane).
    Moduł AI zapisuje CV w tle, więc dopasowania do ofert pojawiają się chwilę później.

    Raises:
        HTTPException: 401/403 jak w ``require_role`` (także niepotwierdzony e-mail),
            404, gdy brak szkicu lub wygasł,
            409, gdy to CV jest już zapisane, 422 przy niepoprawnych atrybutach,
            429 po przekroczeniu limitu żądań do modułu AI, 502/503, gdy moduł AI albo Redis nie działa.
    """
    return await cv_service.save_cv(db, user, body, ai_module_client, redis)


@router.get(
    "/save-status/{cv_id}", response_model=SaveStatusResponse, summary="Stan zapisu własnego CV"
)
async def get_cv_save_status(
    cv_id: UUID,
    user: UserEntity = Depends(_candidate),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
):
    """Mówi, czy moduł AI skończył zapis CV zlecony przez ``/save``.

    ``queued`` i ``processing`` znaczą, że zapis trwa. Po ``failed`` CV trzeba usunąć
    i dodać od nowa.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy kandydat nie ma takiego CV,
            502/503, gdy moduł AI nie działa.
    """
    return await cv_service.get_cv_save_status(db, user, cv_id, ai_module_client)


@router.get(
    "/attributes/{cv_id}", response_model=CVAttributesResponse, summary="Atrybuty własnego CV"
)
async def get_cv_attributes(
    cv_id: UUID,
    user: UserEntity = Depends(_candidate),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
):
    """Zwraca atrybuty CV (kategorie, skille, doświadczenie) z modułu AI, np. do edycji.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy kandydat nie ma takiego CV,
            409, gdy moduł AI jeszcze kończy zapis CV, 502/503, gdy moduł AI nie działa.
    """
    return await cv_service.get_cv_attributes(db, user, cv_id, ai_module_client)


@router.patch(
    "/attributes/{cv_id}",
    response_model=CVAttributesResponse,
    dependencies=[Depends(ai_module_rate_limit)],
    summary="Edycja atrybutów własnego CV",
)
async def update_cv_attributes(
    cv_id: UUID,
    body: CVAttributesUpdateRequest,
    user: UserEntity = Depends(_candidate),
    db: AsyncSession = Depends(get_db),
    ai_module_client: AIModuleClient = Depends(get_ai_module_client),
):
    """Zmienia podane atrybuty CV w module AI; pominięte pola zostają bez zmian.

    ``skills`` zastępuje całą listę. Moduł AI sprawdza wartości (lista kategorii
    i poziomów doświadczenia, limity i moderacja skilli) i liczy dopasowania od nowa.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy kandydat nie ma takiego CV,
            409, gdy moduł AI jeszcze kończy zapis CV, 422 przy niepoprawnych
            atrybutach, 429 po przekroczeniu limitu żądań do modułu AI, 502/503,
            gdy moduł AI nie działa.
    """
    return await cv_service.update_cv_attributes(db, user, cv_id, body, ai_module_client)


@router.delete("/delete/{cv_id}", summary="Usunięcie własnego CV")
async def delete_cv(
    cv_id: UUID,
    user: UserEntity = Depends(_candidate),
    db: AsyncSession = Depends(get_db),
):
    """Usuwa CV kandydata z bazy, a w tle z modułu AI (z dopasowaniami) i plik PDF.

    Gdy to było aktywne CV, kandydat zostaje bez aktywnego CV. CV wysłanego
    z aplikacją nie da się usunąć.

    Raises:
        HTTPException: 401/403 jak w ``require_role``, 404, gdy kandydat nie ma takiego CV,
            409, gdy CV jest dołączone do aplikacji.
    """
    await cv_service.delete_cv(db, user, cv_id)

    return "CV successfully deleted!"
