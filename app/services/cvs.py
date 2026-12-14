"""Dodawanie CV kandydata w dwóch krokach, razem z modułem AI.

1. ``process_cv``: przeskanowany PDF idzie do modułu AI, który zwraca szkic atrybutów.
   Plik trafia do SeaweedFS, a dane potrzebne do zapisu do szkicu w Redisie
   (``cv_upload:{file_uuid}``, ważny ``CV_DRAFT_TTL_SECONDS``).
2. ``save_cv``: zatwierdzone atrybuty idą do modułu AI, a w bazie powstaje wiersz
   ``cv_files``. Plik nie jest wysyłany drugi raz, więc nie trzeba go ponownie skanować.
"""

import json
import logging
from datetime import UTC, datetime
from pathlib import PurePosixPath
from uuid import UUID, uuid4

from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.ai_module import AIModuleClient, AIServiceError, AIServiceResponseError
from app.clients.storage import Storage, StorageError
from app.models.domain import CVFileEntity, UserEntity
from app.models.schemas import (
    CVAttributesResponse,
    CVAttributesUpdateRequest,
    CVDraftResponse,
    CVSaveRequest,
)
from app.resources.constants import CV_DRAFT_TTL_SECONDS, CV_FILENAME_MAX_LENGTH
from app.services.ai_errors import ai_errors

logger = logging.getLogger(__name__)

_DEFAULT_FILENAME = "cv.pdf"


def _draft_key(file_uuid: UUID) -> str:
    return f"cv_upload:{file_uuid}"


def _storage_prefix(user_id: UUID) -> str:
    """Prefiks kluczy plików CV kandydata w magazynie (``cvs/{user_id}/``)."""
    return f"cvs/{user_id}/"


def clean_filename(filename: str | None) -> str:
    """Zostawia samą nazwę pliku (bez ścieżki) przyciętą do długości kolumny.

    Przeglądarki zwykle wysyłają samą nazwę, ale ``filename`` w multipart może
    zawierać dowolną ścieżkę (też z ``\\``), więc ufamy tylko ostatniemu członowi.
    """
    name = PurePosixPath((filename or "").replace("\\", "/")).name.strip()
    return name[:CV_FILENAME_MAX_LENGTH] or _DEFAULT_FILENAME


async def process_cv(
    user: UserEntity,
    data: bytes,
    filename: str,
    ai_module_client: AIModuleClient,
    storage: Storage,
    redis: Redis,
) -> CVDraftResponse:
    """Wysyła przeskanowany PDF do modułu AI i zapisuje plik oraz szkic do ``save_cv``.

    Plik jest zapisywany dopiero po akceptacji przez moduł AI, żeby odrzucone CV
    nie zostawały w magazynie. Moment wywołania jest zapisywany jako moment zgody.

    Raises:
        HTTPException: kody z modułu AI (np. 422 przy niedozwolonej treści),
            502/503 przy błędzie modułu AI, 503, gdy magazyn plików albo Redis
            jest niedostępny.
    """
    consent_at = datetime.now(UTC)
    file_uuid = uuid4()

    with ai_errors("CV"):
        draft = await ai_module_client.process_cv(user.id, file_uuid, filename, data)

    storage_path = f"{_storage_prefix(user.id)}{file_uuid}.pdf"
    try:
        await storage.put(storage_path, data, "application/pdf")
    except StorageError:
        logger.exception("File storage unavailable, CV not saved")
        raise HTTPException(503, "File storage is unavailable, try again later!")

    try:
        await redis.set(
            _draft_key(file_uuid),
            json.dumps(
                {
                    "user_id": str(user.id),
                    "filename": filename,
                    "storage_path": storage_path,
                    "consent_at": consent_at.isoformat(),
                }
            ),
            ex=CV_DRAFT_TTL_SECONDS,
        )
    except RedisError:
        logger.exception("Redis unavailable, CV draft not saved")
        raise HTTPException(503, "Service temporarily unavailable, try again later!")

    return CVDraftResponse(
        file_uuid=file_uuid,
        filename=filename,
        job_categories=draft.get("job_categories") or [],
        skills=draft.get("skills") or [],
        experience=draft.get("experience"),
    )


async def _load_draft(redis: Redis, user: UserEntity, file_uuid: UUID) -> dict:
    """Zwraca szkic CV kandydata z Redisa.

    Szkic innego kandydata jest traktowany jak nieistniejący.

    Raises:
        HTTPException: 404, gdy szkicu nie ma, wygasł albo należy do kogoś innego,
            503, gdy Redis jest niedostępny.
    """
    try:
        raw = await redis.get(_draft_key(file_uuid))
    except RedisError:
        logger.exception("Redis unavailable, CV draft not read")
        raise HTTPException(503, "Service temporarily unavailable, try again later!")

    draft = json.loads(raw) if raw is not None else None
    if draft is None or draft["user_id"] != str(user.id):
        raise HTTPException(404, "CV draft not found or expired!")
    return draft


async def save_cv(
    db: AsyncSession,
    user: UserEntity,
    body: CVSaveRequest,
    ai_module_client: AIModuleClient,
    redis: Redis,
) -> CVFileEntity:
    """Zatwierdza atrybuty szkicu w module AI i zapisuje CV w bazie jako aktywne.

    Nowe CV staje się aktywne, a poprzednie aktywne CV kandydata jest dezaktywowane
    (tak samo robi moduł AI). Wiersz jest zapisywany (``flush``) przed wywołaniem
    modułu AI, żeby ograniczenia bazy (np. drugi zapis tego samego szkicu)
    zadziałały, zanim CV trafi do modułu AI. Gdy moduł AI odrzuci atrybuty,
    transakcja jest wycofywana. Gdy po akceptacji nie uda się commit, CV jest
    usuwane z modułu AI, żeby oba miejsca się zgadzały.

    Raises:
        HTTPException: 404, gdy brak szkicu, 409, gdy to CV jest już zapisane,
            kody z modułu AI (np. 422 przy niepoprawnych atrybutach), 502/503
            przy błędzie modułu AI, 503, gdy Redis jest niedostępny.
    """
    draft = await _load_draft(redis, user, body.file_uuid)

    await db.execute(
        update(CVFileEntity)
        .where(CVFileEntity.candidate_id == user.id, CVFileEntity.is_active.is_(True))
        .values(is_active=False)
    )
    cv = CVFileEntity(
        id=body.file_uuid,
        candidate_id=user.id,
        filename=draft["filename"],
        storage_path=draft["storage_path"],
        is_active=True,
        consent_at=datetime.fromisoformat(draft["consent_at"]),
    )
    db.add(cv)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "This CV is already saved!")

    try:
        with ai_errors("CV"):
            await ai_module_client.save_cv(
                user.id, body.file_uuid, body.job_categories, body.skills, body.experience
            )
    except HTTPException:
        await db.rollback()
        raise

    try:
        await db.commit()
    except SQLAlchemyError:
        await db.rollback()
        logger.exception("CV %s accepted by AI service but not saved in database", cv.id)
        await _delete_from_ai(ai_module_client, user.id, body.file_uuid)
        raise
    await db.refresh(cv)

    try:
        await redis.delete(_draft_key(body.file_uuid))
    except RedisError:
        # Szkic i tak wygaśnie, a ponowny /save zatrzyma się na kluczu głównym (409).
        logger.warning("Redis unavailable, CV draft %s not deleted", body.file_uuid)

    return cv


async def _delete_from_ai(ai_module_client: AIModuleClient, user_id: UUID, file_uuid: UUID) -> None:
    """Usuwa CV z modułu AI po nieudanym zapisie w bazie; błąd jest tylko logowany.

    Moduł AI zapisuje CV w tle, więc tuż po ``/save`` może go jeszcze nie mieć (404).
    """
    try:
        await ai_module_client.delete_cv(user_id, file_uuid)
    except AIServiceError:
        logger.exception("Could not delete CV %s from AI service, data is out of sync", file_uuid)


async def _get_own_cv(db: AsyncSession, user: UserEntity, cv_id: UUID) -> CVFileEntity:
    """Zwraca CV kandydata.

    Raises:
        HTTPException: 404, gdy kandydat nie ma takiego CV.
    """
    cv = await db.scalar(
        select(CVFileEntity).where(CVFileEntity.id == cv_id, CVFileEntity.candidate_id == user.id)
    )
    if cv is None:
        raise HTTPException(404, "CV not found!")
    return cv


def _attributes_response(cv: CVFileEntity, attributes: dict) -> CVAttributesResponse:
    return CVAttributesResponse(
        id=cv.id,
        filename=cv.filename,
        job_categories=attributes.get("job_categories") or [],
        skills=attributes.get("skills") or [],
        experience=attributes["experience"],
    )


async def get_cv_attributes(
    db: AsyncSession, user: UserEntity, cv_id: UUID, ai_module_client: AIModuleClient
) -> CVAttributesResponse:
    """Zwraca atrybuty CV kandydata z modułu AI.

    Raises:
        HTTPException: 404, gdy kandydat nie ma takiego CV, 409, gdy moduł AI jeszcze
            go nie zapisał, 502/503, gdy moduł AI nie działa.
    """
    cv = await _get_own_cv(db, user, cv_id)
    with ai_errors("CV", missing_is_pending=True):
        attributes = await ai_module_client.get_cv_attributes(user.id, cv.id)
    return _attributes_response(cv, attributes)


async def update_cv_attributes(
    db: AsyncSession,
    user: UserEntity,
    cv_id: UUID,
    body: CVAttributesUpdateRequest,
    ai_module_client: AIModuleClient,
) -> CVAttributesResponse:
    """Zmienia atrybuty CV w module AI; pominięte pola zostają bez zmian.

    Atrybuty CV są tylko w module AI, więc baza backendu się nie zmienia. Moduł AI
    usuwa dotychczasowe dopasowania CV i liczy je od nowa. Puste żądanie tylko
    zwraca obecne atrybuty.

    Raises:
        HTTPException: 404, gdy kandydat nie ma takiego CV, 409, gdy moduł AI jeszcze
            go nie zapisał, kody z modułu AI (np. 422 przy niedozwolonych atrybutach),
            502/503, gdy moduł AI nie działa.
    """
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        return await get_cv_attributes(db, user, cv_id, ai_module_client)

    cv = await _get_own_cv(db, user, cv_id)
    with ai_errors("CV", missing_is_pending=True):
        attributes = await ai_module_client.update_cv_attributes(user.id, cv.id, changes)
    return _attributes_response(cv, attributes)


async def delete_cv(
    db: AsyncSession,
    user: UserEntity,
    cv_id: UUID,
    ai_module_client: AIModuleClient,
    storage: Storage,
) -> None:
    """Usuwa CV kandydata z bazy, modułu AI (z dopasowaniami) i plik z magazynu.

    Kolejność jak przy zapisie: ``DELETE`` w bazie (bez commita), potem moduł AI,
    a na końcu commit. Dzięki temu CV wysłanego z aplikacją (klucz obcy bez
    ``ondelete``) nie da się usunąć, zanim zniknie z modułu AI, a gdy moduł AI
    nie działa, transakcja jest wycofywana i CV zostaje. Brak CV w module AI (404)
    nie jest błędem: nie ma tam czego usuwać. Usunięcie aktywnego CV zostawia
    kandydata bez aktywnego CV (tak samo w module AI). Plik jest usuwany po commicie,
    a błąd magazynu jest tylko logowany.

    Raises:
        HTTPException: 404, gdy kandydat nie ma takiego CV, 409, gdy CV jest
            dołączone do aplikacji, 502/503, gdy moduł AI nie działa.
    """
    try:
        result = await db.execute(
            delete(CVFileEntity)
            .where(CVFileEntity.id == cv_id, CVFileEntity.candidate_id == user.id)
            .returning(CVFileEntity.storage_path)
        )
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "CV is attached to an application and cannot be deleted!")

    storage_path = result.scalar_one_or_none()
    if storage_path is None:
        await db.rollback()
        raise HTTPException(404, "CV not found!")

    try:
        with ai_errors("CV"):
            try:
                await ai_module_client.delete_cv(user.id, cv_id)
            except AIServiceResponseError as e:
                if e.status_code != 404:
                    raise
                logger.warning("CV %s not found in AI service, deleting only locally", cv_id)
    except HTTPException:
        await db.rollback()
        raise

    try:
        await db.commit()
    except SQLAlchemyError:
        await db.rollback()
        logger.exception("CV %s deleted from AI service but not from database", cv_id)
        raise

    try:
        await storage.delete(storage_path)
    except StorageError:
        logger.exception("Could not delete CV file %s, file left in storage", storage_path)


async def delete_all_from_ai_module(ai_module_client: AIModuleClient, user_id: UUID) -> None:
    """Usuwa wszystkie CV kandydata z modułu AI (z dopasowaniami), np. przed usunięciem konta.

    Raises:
        HTTPException: 503, gdy moduł AI jest niedostępny, 502 przy jego błędzie.
    """
    with ai_errors("CV"):
        await ai_module_client.delete_all_cvs(user_id)


async def delete_all_files(storage: Storage, user_id: UUID) -> None:
    """Usuwa z magazynu wszystkie pliki CV kandydata, też te z niezatwierdzonych szkiców.

    Wywoływane po usunięciu konta z bazy, więc błąd jest tylko logowany: konta już
    nie ma i nie da się zwrócić błędu, który kandydat mógłby naprawić ponowieniem.
    """
    prefix = _storage_prefix(user_id)
    try:
        deleted = await storage.delete_prefix(prefix)
    except StorageError:
        logger.exception("Could not delete CV files under %s, files left in storage", prefix)
        return
    logger.info("Deleted %d CV files under %s", deleted, prefix)
