"""Testy formularza aplikacyjnego oferty i aplikacji (``/api/applications``, ``/api/employer/applications``)."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from app.clients.storage import StorageError, StorageObjectNotFoundError
from app.main import app
from app.models.domain import (
    ApplicationEntity,
    ApplicationStatus,
    CandidateProfileEntity,
    CompanyEntity,
    CVFileEntity,
    JobOfferEntity,
    OutboxKind,
    UserEntity,
    UserRole,
)
from app.models.schemas import ApplicationQuestion, JobOfferCreateRequest, JobOfferUpdateRequest
from app.resources.constants import (
    APPLICATION_LIST_MAX_LIMIT,
    APPLICATION_MAX_QUESTIONS,
    APPLICATION_NUMBER_MAX,
    APPLICATION_SHORT_TEXT_MAX_LENGTH,
)
from app.services.applications import _build_answers
from tests.conftest import BLACKLISTED_WORD, bearer, make_user, queued

client = TestClient(app)

URL = "/api/applications"
EMPLOYER_URL = "/api/employer/applications"

MATCH = {
    "passed": False,
    "rejection_reasons": ["experience"],
    "final_score": 0.73,
    "required_score": 0.8,
    "required_coverage": 1.0,
    "optional_score": 0.0,
    "optional_coverage": 0.0,
    "shared_categories": ["Marketing"],
    "matched_required": [{"skill": "SQL", "best_cv_skill": "PostgreSQL", "similarity": 0.8}],
    "matched_optional": [],
}


def _question(type_: str, **fields) -> ApplicationQuestion:
    return ApplicationQuestion.model_validate(
        {"id": "q", "label": "Pytanie", "type": type_} | fields
    )


def _offer_body(**overrides) -> dict[str, Any]:
    return {
        "title": "Python developer",
        "description": "Opis",
        "work_mode": "remote",
        "contract_type": "b2b",
        "salary_min": 1,
        "salary_max": 2,
        "salary_period": "month",
        "expires_at": datetime.now(UTC) + timedelta(days=30),
    } | overrides


def _result(row: tuple | None) -> MagicMock:
    result = MagicMock()
    result.first.return_value = row
    return result


# --- formularz w ofercie ---


def test_question_id_is_generated_and_survives_draft() -> None:
    offer = JobOfferCreateRequest.model_validate(
        _offer_body(application_form=[{"label": " Dlaczego my? ", "type": "long_text"}])
    )
    restored = JobOfferCreateRequest.model_validate(offer.model_dump(mode="json"))

    assert offer.application_form[0].id
    assert offer.application_form[0].label == "Dlaczego my?"
    assert restored.application_form == offer.application_form


@pytest.mark.parametrize(
    "form",
    [
        [{"label": "", "type": "short_text"}],
        [{"label": "A", "type": "unknown"}],
        [{"label": "A", "type": "short_text", "options": ["x", "y"]}],
        [{"label": "A", "type": "single_choice"}],
        [{"label": "A", "type": "multi_choice", "options": ["x"]}],
        [{"label": "A", "type": "single_choice", "options": ["x", " x "]}],
        [{"id": "a", "label": "A", "type": "number"}, {"id": "a", "label": "B", "type": "number"}],
        [{"label": "A", "type": "number"}] * (APPLICATION_MAX_QUESTIONS + 1),
    ],
)
def test_invalid_form_is_rejected(form) -> None:
    with pytest.raises(ValidationError):
        JobOfferCreateRequest.model_validate(_offer_body(application_form=form))


def test_form_cannot_be_null_on_update() -> None:
    with pytest.raises(ValidationError):
        JobOfferUpdateRequest(application_form=None)
    assert JobOfferUpdateRequest(application_form=[]).application_form == []


def test_offer_update_stores_questions_with_ids(session) -> None:
    user = make_user(UserRole.EMPLOYER, "hash")
    company = CompanyEntity(id=uuid4(), owner_user_id=user.id)
    now = datetime.now(UTC)
    fields = _offer_body(
        id=uuid4(), company_id=company.id, city=None, salary_currency="PLN", status="active"
    )
    offer = JobOfferEntity(**fields, active_from=now, created_at=now)
    session.get = AsyncMock(return_value=user)
    session.scalar = AsyncMock(side_effect=[company, offer])
    form = [{"id": "stare", "label": "A", "type": "number"}, {"label": "B", "type": "boolean"}]

    response = client.patch(
        f"/api/employer/offers/attributes/{offer.id}",
        json={"application_form": form},
        headers=bearer(user),
    )

    assert response.status_code == 200
    assert offer.application_form is not None
    assert offer.application_form[0]["id"] == "stare"
    # Nadane id i wartości domyślne muszą trafić do bazy, inaczej zmieniałyby się przy odczycie.
    assert offer.application_form[1]["id"]
    assert offer.application_form[1]["required"] is True
    assert response.json()["application_form"] == offer.application_form


# --- odpowiedzi ---


@pytest.mark.parametrize(
    ("question", "value"),
    [
        (_question("short_text"), "Tak"),
        (_question("long_text"), "Dłuższy tekst"),
        (_question("number"), 0),
        (_question("number"), 2.5),
        (_question("boolean"), False),
        (_question("single_choice", options=["a", "b"]), "b"),
        (_question("multi_choice", options=["a", "b"]), ["a", "b"]),
    ],
)
def test_valid_answers(question, value) -> None:
    answer = _build_answers([question], {"q": value})[0]

    assert answer.value == value
    assert answer.label == "Pytanie"


@pytest.mark.parametrize(
    ("question", "value"),
    [
        (_question("short_text"), 1),
        (_question("short_text"), "a" * (APPLICATION_SHORT_TEXT_MAX_LENGTH + 1)),
        (_question("long_text"), "a\x00b"),
        (_question("number"), "3"),
        (_question("number"), True),
        (_question("number"), APPLICATION_NUMBER_MAX + 1),
        (_question("number"), float("nan")),
        (_question("boolean"), 1),
        (_question("boolean"), "true"),
        (_question("single_choice", options=["a", "b"]), "c"),
        (_question("single_choice", options=["a", "b"]), ["a"]),
        (_question("multi_choice", options=["a", "b"]), "a"),
        (_question("multi_choice", options=["a", "b"]), ["a", "c"]),
        (_question("multi_choice", options=["a", "b"]), ["a", "a"]),
    ],
)
def test_invalid_answers(question, value) -> None:
    with pytest.raises(HTTPException) as exc_info:
        _build_answers([question], {"q": value})

    assert exc_info.value.status_code == 422


@pytest.mark.parametrize("answers", [{}, {"q": None}, {"q": "   "}])
def test_missing_answer(answers) -> None:
    with pytest.raises(HTTPException) as exc_info:
        _build_answers([_question("short_text")], answers)
    assert exc_info.value.status_code == 422

    optional = _question("short_text", required=False)
    assert _build_answers([optional], answers)[0].value is None


def test_answer_to_unknown_question_is_rejected() -> None:
    with pytest.raises(HTTPException) as exc_info:
        _build_answers([], {"old": "x"})

    assert exc_info.value.status_code == 422


# --- kandydat ---


@pytest.fixture
def candidate(session) -> UserEntity:
    """Zalogowany kandydat z aktywnym CV i widoczna oferta z jednym pytaniem."""
    user = make_user(UserRole.CANDIDATE, "hash")
    cv = CVFileEntity(id=uuid4(), candidate_id=user.id, filename="cv.pdf", is_active=True)
    offer = JobOfferEntity(
        id=uuid4(),
        title="Python developer",
        application_form=[_question("short_text").model_dump(mode="json")],
    )
    session.get = AsyncMock(return_value=user)
    session.scalar = AsyncMock(return_value=cv)
    session.execute = AsyncMock(return_value=_result((offer, "Firma")))
    return user


def _apply(user: UserEntity, **overrides):
    body = {"offer_id": str(uuid4()), "answers": {"q": "Tak"}} | overrides
    return client.post(URL, json=body, headers=bearer(user))


def test_apply_saves_answers_with_questions(candidate, session) -> None:
    response = _apply(candidate)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "submitted"
    assert body["offer_title"] == "Python developer"
    assert body["cv_filename"] == "cv.pdf"
    application = session.add.call_args_list[0].args[0]
    assert application.candidate_id == candidate.id
    assert application.answers == [
        {"question_id": "q", "label": "Pytanie", "type": "short_text", "value": "Tak"}
    ]
    # Liczenie dopasowania zlecone w tej samej transakcji.
    assert queued(session) == [(OutboxKind.APPLICATION_MATCH, application.id, candidate.id, False)]
    session.commit.assert_awaited_once()


def test_apply_requires_verified_candidate(candidate, session) -> None:
    candidate.email_verified_at = None
    assert _apply(candidate).status_code == 403

    candidate.email_verified_at = datetime.now(UTC)
    candidate.role = UserRole.EMPLOYER
    assert _apply(candidate).status_code == 403
    session.add.assert_not_called()


def test_apply_to_invisible_offer_returns_404(candidate, session) -> None:
    session.execute.return_value = _result(None)

    assert _apply(candidate).status_code == 404


@pytest.mark.parametrize(("body", "status_code"), [({}, 409), ({"cv_id": str(uuid4())}, 404)])
def test_apply_without_cv(candidate, session, body, status_code) -> None:
    session.scalar.return_value = None

    assert _apply(candidate, **body).status_code == status_code
    session.add.assert_not_called()


def test_apply_twice_returns_409(candidate, session) -> None:
    error = Exception('violates unique constraint "uq_applications_offer_candidate"')
    session.commit.side_effect = IntegrityError("INSERT", {}, error)

    response = _apply(candidate)

    assert response.status_code == 409
    assert response.json()["detail"] == "You have already applied for this offer!"
    session.rollback.assert_awaited_once()


def test_apply_blacklisted_answer_returns_422(candidate, session) -> None:
    assert _apply(candidate, answers={"q": BLACKLISTED_WORD}).status_code == 422
    session.add.assert_not_called()


# --- pracodawca ---


@pytest.fixture
def employer(session) -> UserEntity:
    """Zalogowany pracodawca z firmą."""
    user = make_user(UserRole.EMPLOYER, "hash")
    session.get = AsyncMock(return_value=user)
    session.scalar = AsyncMock(return_value=CompanyEntity(id=uuid4(), owner_user_id=user.id))
    return user


def _application(session, status: ApplicationStatus) -> ApplicationEntity:
    """Aplikacja zwracana przez atrapę sesji razem z danymi kandydata."""
    applied_at = datetime.now(UTC) - timedelta(days=1)
    application = ApplicationEntity(
        id=uuid4(),
        offer_id=uuid4(),
        status=status,
        answers=None,
        applied_at=applied_at,
        status_changed_at=applied_at,
    )
    profile = CandidateProfileEntity(first_name="Jan", last_name="Kowalski", phone=None)
    row = (application, profile, "jan@example.com", "Python developer", "cv.pdf")
    session.execute = AsyncMock(return_value=_result(row))
    return application


@pytest.mark.parametrize(
    ("before", "after"),
    [("submitted", "in_review"), ("in_review", "in_review"), ("rejected", "rejected")],
)
def test_opening_marks_only_new_application(employer, session, before, after) -> None:
    application = _application(session, ApplicationStatus(before))

    response = client.get(f"{EMPLOYER_URL}/{application.id}", headers=bearer(employer))

    assert response.status_code == 200
    assert response.json()["status"] == after
    assert response.json()["email"] == "jan@example.com"
    assert (application.status_changed_at > application.applied_at) == (before != after)
    session.commit.assert_awaited_once()


def test_details_explain_match(employer, session) -> None:
    application = _application(session, ApplicationStatus.IN_REVIEW)
    url = f"{EMPLOYER_URL}/{application.id}"

    pending = client.get(url, headers=bearer(employer)).json()
    application.match_score, application.match_details = MATCH["final_score"], MATCH
    scored = client.get(url, headers=bearer(employer)).json()

    assert (pending["match_score"], pending["meets_requirements"], pending["match"]) == (None,) * 3
    assert (scored["match_score"], scored["meets_requirements"]) == (0.73, False)
    assert scored["match"] == MATCH


def test_list_is_sorted_by_match(employer, session) -> None:
    application = _application(session, ApplicationStatus.SUBMITTED)
    application.match_score, application.match_details = MATCH["final_score"], MATCH
    profile = CandidateProfileEntity(first_name="Jan", last_name="Kowalski")
    result = MagicMock()
    result.all.return_value = [(application, profile)]
    session.execute = AsyncMock(return_value=result)
    session.scalar = AsyncMock(side_effect=[CompanyEntity(id=uuid4()), application.offer_id, 1])

    response = client.get(f"{EMPLOYER_URL}/offer/{application.offer_id}", headers=bearer(employer))

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert (item["match_score"], item["meets_requirements"]) == (0.73, False)
    assert application.status == ApplicationStatus.SUBMITTED
    statement = session.execute.await_args_list[0].args[0]
    order = str(statement.compile(dialect=postgresql.dialect())).split("ORDER BY ")[1]
    # Najpierw spełniający wymagania, w grupach według wyniku.
    passed, score, applied_at = order.split(", ")[:3]
    assert "match_details" in passed and passed.endswith("DESC NULLS LAST")
    assert score == "applications.match_score DESC NULLS LAST"
    assert applied_at == "applications.applied_at DESC"


@pytest.mark.parametrize(
    ("status", "status_code"),
    [("in_review", 200), ("accepted", 200), ("rejected", 200), ("submitted", 422), ("x", 422)],
)
def test_change_status(employer, session, status, status_code) -> None:
    application = _application(session, ApplicationStatus.SUBMITTED)

    response = client.put(
        f"{EMPLOYER_URL}/{application.id}/status", json={"status": status}, headers=bearer(employer)
    )

    assert response.status_code == status_code
    assert application.status == (status if status_code == 200 else "submitted")


def test_foreign_application_returns_404(employer, session) -> None:
    session.execute = AsyncMock(return_value=_result(None))
    headers = bearer(employer)

    assert client.get(f"{EMPLOYER_URL}/{uuid4()}", headers=headers).status_code == 404
    response = client.put(
        f"{EMPLOYER_URL}/{uuid4()}/status", json={"status": "accepted"}, headers=headers
    )
    assert response.status_code == 404


def test_candidate_cannot_use_employer_endpoints(candidate) -> None:
    headers = bearer(candidate)

    for path in (f"/offer/{uuid4()}", f"/{uuid4()}", f"/{uuid4()}/cv"):
        assert client.get(EMPLOYER_URL + path, headers=headers).status_code == 403


def test_list_limit_is_checked(employer) -> None:
    response = client.get(
        f"{EMPLOYER_URL}/offer/{uuid4()}",
        params={"limit": APPLICATION_LIST_MAX_LIMIT + 1},
        headers=bearer(employer),
    )

    assert response.status_code == 422


def _download_cv(employer: UserEntity, session):
    company = CompanyEntity(id=uuid4(), owner_user_id=employer.id)
    cv = CVFileEntity(id=uuid4(), filename='CV "Żółć".pdf', storage_path="cvs/1/2.pdf")
    session.scalar = AsyncMock(side_effect=[company, cv])
    return client.get(f"{EMPLOYER_URL}/{uuid4()}/cv", headers=bearer(employer))


def test_download_cv(employer, session, fake_storage) -> None:
    fake_storage.get = AsyncMock(return_value=b"%PDF-1.7")

    response = _download_cv(employer, session)

    assert response.status_code == 200
    assert response.content == b"%PDF-1.7"
    assert response.headers["Content-Type"] == "application/pdf"
    assert response.headers["Content-Disposition"] == (
        "attachment; filename*=UTF-8''CV%20%22%C5%BB%C3%B3%C5%82%C4%87%22.pdf"
    )
    fake_storage.get.assert_awaited_once_with("cvs/1/2.pdf")


@pytest.mark.parametrize(
    ("error", "status_code"), [(StorageObjectNotFoundError("x"), 404), (StorageError("x"), 503)]
)
def test_download_cv_storage_errors(employer, session, fake_storage, error, status_code) -> None:
    fake_storage.get = AsyncMock(side_effect=error)

    assert _download_cv(employer, session).status_code == status_code
