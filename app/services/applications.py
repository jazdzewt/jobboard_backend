"""Aplikacje kandydatów na oferty: składanie, przeglądanie i zmiana statusu.

Statusy: ``submitted`` po złożeniu, ``in_review`` od pierwszego otwarcia szczegółów przez
pracodawcę, potem ``accepted`` albo ``rejected``. Odpowiedzi są zapisywane razem z treścią
pytań, więc pracodawca może zmieniać formularz oferty także po pierwszych aplikacjach.

Wynik dopasowania CV do oferty liczy moduł AI, a do aplikacji zapisuje go w tle outbox.
"""

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.storage import Storage, StorageError, StorageObjectNotFoundError
from app.models.domain import (
    ApplicationEntity,
    ApplicationQuestionType,
    ApplicationStatus,
    CandidateProfileEntity,
    CompanyEntity,
    CVFileEntity,
    JobOfferEntity,
    OutboxKind,
    UserEntity,
)
from app.models.schemas import (
    ApplicationAnswer,
    ApplicationCreateRequest,
    ApplicationQuestion,
    CandidateApplicationItem,
    CandidateApplicationListResponse,
    CandidateApplicationResponse,
    EmployerApplicationItem,
    EmployerApplicationListParams,
    EmployerApplicationListResponse,
    EmployerApplicationResponse,
    PageParams,
)
from app.resources.constants import (
    APPLICATION_LONG_TEXT_MAX_LENGTH,
    APPLICATION_NUMBER_MAX,
    APPLICATION_SHORT_TEXT_MAX_LENGTH,
)
from app.services.offer_search import offer_visible
from app.services.outbox import enqueue

logger = logging.getLogger(__name__)


# --- formularz ---


def _check_text(value: Any, max_length: int) -> None:
    if not isinstance(value, str):
        raise ValueError("expected text")
    # Postgres nie przyjmuje znaku NUL w JSONB.
    if "\x00" in value:
        raise ValueError("text contains a forbidden character")
    if len(value) > max_length:
        raise ValueError(f"text is longer than {max_length} characters")


def _check_answer(question: ApplicationQuestion, value: Any) -> None:
    """Sprawdza, czy odpowiedź pasuje do typu pytania.

    Raises:
        ValueError: gdy wartość ma zły typ, jest za długa albo spoza listy opcji.
    """
    match question.type:
        case ApplicationQuestionType.SHORT_TEXT:
            _check_text(value, APPLICATION_SHORT_TEXT_MAX_LENGTH)
        case ApplicationQuestionType.LONG_TEXT:
            _check_text(value, APPLICATION_LONG_TEXT_MAX_LENGTH)
        case ApplicationQuestionType.NUMBER:
            # ``bool`` jest w Pythonie podtypem ``int``.
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ValueError("expected a number")
            # Zapis z ``not`` odrzuca też NaN.
            if not abs(value) <= APPLICATION_NUMBER_MAX:
                raise ValueError("number is out of range")
        case ApplicationQuestionType.BOOLEAN:
            if not isinstance(value, bool):
                raise ValueError("expected true or false")
        case ApplicationQuestionType.SINGLE_CHOICE:
            if value not in question.options:
                raise ValueError("value is not one of the options")
        case ApplicationQuestionType.MULTI_CHOICE:
            if not isinstance(value, list) or any(v not in question.options for v in value):
                raise ValueError("expected a list of values from the options")
            if len(set(value)) != len(value):
                raise ValueError("options cannot be repeated")


def _build_answers(
    form: list[ApplicationQuestion], answers: dict[str, Any]
) -> list[ApplicationAnswer]:
    """Łączy odpowiedzi z pytaniami formularza, w kolejności pytań.

    Raises:
        HTTPException: 422 przy braku odpowiedzi na wymagane pytanie, złej wartości albo
            odpowiedzi na pytanie, którego nie ma w formularzu (np. zmienił go pracodawca).
    """
    if answers.keys() - {question.id for question in form}:
        raise HTTPException(422, "Application form has changed, reload the offer!")

    result = []
    for question in form:
        value = answers.get(question.id)
        if isinstance(value, str):
            value = value.strip()
        # ``False`` i ``0`` to odpowiedzi, a pusty tekst i pusta lista to ich brak.
        if value is None or value == "" or value == []:
            if question.required:
                raise HTTPException(422, f"Answer is required: {question.label}")
            value = None
        else:
            try:
                _check_answer(question, value)
            except ValueError as e:
                raise HTTPException(422, f"Invalid answer to '{question.label}': {e}!")
        result.append(
            ApplicationAnswer(
                question_id=question.id, label=question.label, type=question.type, value=value
            )
        )
    return result


# --- kandydat ---


async def _get_cv(db: AsyncSession, user: UserEntity, cv_id: UUID | None) -> CVFileEntity:
    """Zwraca wskazane albo aktywne CV kandydata.

    Raises:
        HTTPException: 404, gdy kandydat nie ma wskazanego CV, 409, gdy nie ma aktywnego.
    """
    statement = select(CVFileEntity).where(CVFileEntity.candidate_id == user.id)
    if cv_id is not None:
        statement = statement.where(CVFileEntity.id == cv_id)
    else:
        statement = statement.where(CVFileEntity.is_active.is_(True))

    cv = await db.scalar(statement)
    if cv is None:
        if cv_id is not None:
            raise HTTPException(404, "CV not found!")
        raise HTTPException(409, "You have no active CV, add one before applying!")
    return cv


def _candidate_item(
    application: ApplicationEntity, offer_title: str, company_name: str
) -> dict[str, Any]:
    return {
        "id": application.id,
        "offer_id": application.offer_id,
        "offer_title": offer_title,
        "company_name": company_name,
        "status": application.status,
        "applied_at": application.applied_at,
        "status_changed_at": application.status_changed_at,
    }


async def create_application(
    db: AsyncSession, user: UserEntity, body: ApplicationCreateRequest
) -> CandidateApplicationResponse:
    """Składa aplikację na widoczną ofertę.

    Ponowną aplikację na tę samą ofertę zatrzymuje ograniczenie ``UNIQUE`` w bazie,
    więc działa to też przy równoległych żądaniach.

    Raises:
        HTTPException: 404, gdy oferty nie ma albo nie jest widoczna lub kandydat nie ma
            wskazanego CV, 409, gdy kandydat już aplikował albo nie ma aktywnego CV,
            422 przy odpowiedziach niezgodnych z formularzem.
    """
    row = (
        await db.execute(
            select(JobOfferEntity, CompanyEntity.name)
            .join(CompanyEntity, CompanyEntity.id == JobOfferEntity.company_id)
            .where(JobOfferEntity.id == body.offer_id, offer_visible(datetime.now(UTC)))
        )
    ).first()
    if row is None:
        raise HTTPException(404, "Offer not found!")
    offer, company_name = row

    form = [ApplicationQuestion.model_validate(q) for q in offer.application_form or []]
    answers = _build_answers(form, body.answers)
    cv = await _get_cv(db, user, body.cv_id)
    offer_title, cv_id, cv_filename = offer.title, cv.id, cv.filename

    now = datetime.now(UTC)
    application = ApplicationEntity(
        id=uuid4(),
        offer_id=offer.id,
        candidate_id=user.id,
        cv_file_id=cv_id,
        status=ApplicationStatus.SUBMITTED,
        answers=[answer.model_dump(mode="json") for answer in answers],
        applied_at=now,
        status_changed_at=now,
    )
    db.add(application)
    enqueue(db, OutboxKind.APPLICATION_MATCH, application.id, user.id)
    try:
        await db.commit()
    except IntegrityError as e:
        await db.rollback()
        if "uq_applications_offer_candidate" in str(e.orig):
            raise HTTPException(409, "You have already applied for this offer!")
        # Oferta albo CV zostały usunięte między odczytem a zapisem.
        raise HTTPException(409, "Offer or CV is no longer available!")

    return CandidateApplicationResponse(
        **_candidate_item(application, offer_title, company_name),
        cv_id=cv_id,
        cv_filename=cv_filename,
        answers=answers,
    )


async def list_candidate_applications(
    db: AsyncSession, user: UserEntity, params: PageParams
) -> CandidateApplicationListResponse:
    """Zwraca własne aplikacje kandydata, od najnowszych, także na oferty już niewidoczne."""
    own = ApplicationEntity.candidate_id == user.id
    total = await db.scalar(select(func.count()).select_from(ApplicationEntity).where(own))
    rows = await db.execute(
        select(ApplicationEntity, JobOfferEntity.title, CompanyEntity.name)
        .join(JobOfferEntity, JobOfferEntity.id == ApplicationEntity.offer_id)
        .join(CompanyEntity, CompanyEntity.id == JobOfferEntity.company_id)
        .where(own)
        .order_by(ApplicationEntity.applied_at.desc(), ApplicationEntity.id)
        .limit(params.limit)
        .offset(params.offset)
    )
    return CandidateApplicationListResponse(
        total=total or 0,
        items=[CandidateApplicationItem(**_candidate_item(*row)) for row in rows.all()],
    )


async def get_candidate_application(
    db: AsyncSession, user: UserEntity, application_id: UUID
) -> CandidateApplicationResponse:
    """Zwraca własną aplikację kandydata z odpowiedziami.

    Raises:
        HTTPException: 404, gdy kandydat nie ma takiej aplikacji.
    """
    row = (
        await db.execute(
            select(
                ApplicationEntity, JobOfferEntity.title, CompanyEntity.name, CVFileEntity.filename
            )
            .join(JobOfferEntity, JobOfferEntity.id == ApplicationEntity.offer_id)
            .join(CompanyEntity, CompanyEntity.id == JobOfferEntity.company_id)
            .join(CVFileEntity, CVFileEntity.id == ApplicationEntity.cv_file_id)
            .where(
                ApplicationEntity.id == application_id, ApplicationEntity.candidate_id == user.id
            )
        )
    ).first()
    if row is None:
        raise HTTPException(404, "Application not found!")
    application, offer_title, company_name, cv_filename = row

    return CandidateApplicationResponse(
        **_candidate_item(application, offer_title, company_name),
        cv_id=application.cv_file_id,
        cv_filename=cv_filename,
        answers=application.answers or [],
    )


# --- pracodawca ---


def _employer_item(
    application: ApplicationEntity, profile: CandidateProfileEntity
) -> dict[str, Any]:
    return {
        "id": application.id,
        "offer_id": application.offer_id,
        "first_name": profile.first_name,
        "last_name": profile.last_name,
        "status": application.status,
        "applied_at": application.applied_at,
        "status_changed_at": application.status_changed_at,
        "match_score": application.match_score,
        "meets_requirements": (application.match_details or {}).get("passed"),
    }


async def list_offer_applications(
    db: AsyncSession,
    company: CompanyEntity,
    offer_id: UUID,
    params: EmployerApplicationListParams,
) -> EmployerApplicationListResponse:
    """Zwraca aplikacje na ofertę firmy, od najlepiej dopasowanych. Nie zmienia ich statusu.

    Najpierw kandydaci spełniający wymagania oferty, potem niespełniający (w obu grupach
    według wyniku), a na końcu aplikacje bez policzonego wyniku, od najnowszych.

    Raises:
        HTTPException: 404, gdy firma nie ma takiej oferty.
    """
    owned = await db.scalar(
        select(JobOfferEntity.id).where(
            JobOfferEntity.id == offer_id, JobOfferEntity.company_id == company.id
        )
    )
    if owned is None:
        raise HTTPException(404, "Offer not found!")

    conditions = [ApplicationEntity.offer_id == offer_id]
    if params.status is not None:
        conditions.append(ApplicationEntity.status == params.status)

    total = await db.scalar(select(func.count()).select_from(ApplicationEntity).where(*conditions))
    rows = await db.execute(
        select(ApplicationEntity, CandidateProfileEntity)
        .join(
            CandidateProfileEntity, CandidateProfileEntity.user_id == ApplicationEntity.candidate_id
        )
        .where(*conditions)
        .order_by(
            ApplicationEntity.match_details["passed"].as_boolean().desc().nulls_last(),
            ApplicationEntity.match_score.desc().nulls_last(),
            ApplicationEntity.applied_at.desc(),
            ApplicationEntity.id,
        )
        .limit(params.limit)
        .offset(params.offset)
    )
    return EmployerApplicationListResponse(
        total=total or 0,
        items=[EmployerApplicationItem(**_employer_item(*row)) for row in rows.all()],
    )


async def _set_status(
    db: AsyncSession,
    company: CompanyEntity,
    application_id: UUID,
    status: ApplicationStatus,
    *,
    only_submitted: bool = False,
) -> EmployerApplicationResponse:
    """Ustawia status aplikacji na ofertę firmy i zwraca jej szczegóły.

    Wiersz jest blokowany do końca transakcji, więc otwarcie szczegółów nie nadpisze
    decyzji podjętej w tej samej chwili w innym oknie.

    Args:
        only_submitted: Zmienia status tylko nowej aplikacji, inną zostawia bez zmian.

    Raises:
        HTTPException: 404, gdy firma nie ma takiej aplikacji.
    """
    row = (
        await db.execute(
            select(
                ApplicationEntity,
                CandidateProfileEntity,
                UserEntity.email,
                JobOfferEntity.title,
                CVFileEntity.filename,
            )
            .join(JobOfferEntity, JobOfferEntity.id == ApplicationEntity.offer_id)
            .join(UserEntity, UserEntity.id == ApplicationEntity.candidate_id)
            .join(
                CandidateProfileEntity,
                CandidateProfileEntity.user_id == ApplicationEntity.candidate_id,
            )
            .join(CVFileEntity, CVFileEntity.id == ApplicationEntity.cv_file_id)
            .where(ApplicationEntity.id == application_id, JobOfferEntity.company_id == company.id)
            .with_for_update(of=ApplicationEntity)
        )
    ).first()
    if row is None:
        raise HTTPException(404, "Application not found!")
    application, profile, email, offer_title, cv_filename = row

    if application.status != status and (
        not only_submitted or application.status == ApplicationStatus.SUBMITTED
    ):
        application.status = status
        application.status_changed_at = datetime.now(UTC)
    await db.commit()

    return EmployerApplicationResponse(
        **_employer_item(application, profile),
        offer_title=offer_title,
        email=email,
        phone=profile.phone,
        cv_filename=cv_filename,
        answers=application.answers or [],
        match=application.match_details,
    )


async def open_application(
    db: AsyncSession, company: CompanyEntity, application_id: UUID
) -> EmployerApplicationResponse:
    """Zwraca szczegóły aplikacji; nowa (``submitted``) przechodzi przy tym w ``in_review``.

    Raises:
        HTTPException: 404, gdy firma nie ma takiej aplikacji.
    """
    return await _set_status(
        db, company, application_id, ApplicationStatus.IN_REVIEW, only_submitted=True
    )


async def change_application_status(
    db: AsyncSession, company: CompanyEntity, application_id: UUID, status: ApplicationStatus
) -> EmployerApplicationResponse:
    """Zmienia status aplikacji. Decyzję można potem zmienić.

    Raises:
        HTTPException: 404, gdy firma nie ma takiej aplikacji.
    """
    return await _set_status(db, company, application_id, status)


async def get_application_cv(
    db: AsyncSession, company: CompanyEntity, application_id: UUID, storage: Storage
) -> tuple[bytes, str]:
    """Zwraca plik CV wysłany z aplikacją i jego nazwę.

    Raises:
        HTTPException: 404, gdy firma nie ma takiej aplikacji albo brakuje pliku,
            503, gdy magazyn plików jest niedostępny.
    """
    cv = await db.scalar(
        select(CVFileEntity)
        .join(ApplicationEntity, ApplicationEntity.cv_file_id == CVFileEntity.id)
        .join(JobOfferEntity, JobOfferEntity.id == ApplicationEntity.offer_id)
        .where(ApplicationEntity.id == application_id, JobOfferEntity.company_id == company.id)
    )
    if cv is None:
        raise HTTPException(404, "Application not found!")

    try:
        return await storage.get(cv.storage_path), cv.filename
    except StorageObjectNotFoundError:
        logger.error("CV file %s is missing in storage", cv.id)
        raise HTTPException(404, "CV file not found!")
    except StorageError:
        logger.exception("File storage unavailable, CV not read")
        raise HTTPException(503, "File storage is unavailable, try again later!")
