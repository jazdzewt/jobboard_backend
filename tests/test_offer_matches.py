"""Testy podglądu kandydatów pasujących do oferty (``GET /api/employer/offers/matches/{offer_id}``)."""

from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.clients.ai_module import AIServiceError, AIServiceResponseError
from app.main import app
from app.models.domain import CompanyEntity, JobOfferEntity, UserEntity, UserRole
from app.resources.constants import OFFER_MATCHES_MAX_LIMIT, OFFER_MATCHES_MAX_OFFSET
from tests.conftest import bearer, make_user

client = TestClient(app)

APPLICANT = uuid4()
SCORES = {
    "final_score": 0.73,
    "required_score": 0.8,
    "required_coverage": 1.0,
    "optional_score": 0.0,
    "optional_coverage": 0.0,
    "shared_categories": ["Marketing"],
    "matched_required": [{"skill": "SQL", "best_cv_skill": "PostgreSQL", "similarity": 0.8}],
    "matched_optional": [],
    "cv_categories": ["Marketing"],
    "cv_experience": "3-5",
}


@pytest.fixture
def offer(session) -> tuple[UserEntity, CompanyEntity, JobOfferEntity]:
    """Zalogowany pracodawca, jego firma i oferta, na którą aplikował ``APPLICANT``."""
    user = make_user(UserRole.EMPLOYER, "hash")
    company = CompanyEntity(id=uuid4(), owner_user_id=user.id)
    entity = JobOfferEntity(id=uuid4(), company_id=company.id)
    session.get = AsyncMock(return_value=user)
    session.scalar = AsyncMock(side_effect=[company, entity])
    session.scalars = AsyncMock(return_value=[APPLICANT])
    return user, company, entity


def _get(user: UserEntity, offer_id: UUID, **params):
    return client.get(
        f"/api/employer/offers/matches/{offer_id}", params=params, headers=bearer(user)
    )


def test_candidates_are_anonymous_and_exclude_applicants(offer, fake_ai_module_client) -> None:
    user, company, entity = offer
    user_uuid, file_uuid = str(uuid4()), str(uuid4())
    fake_ai_module_client.get_offer_matches.return_value = {
        "pending": True,
        "total": 45,
        "matches": [SCORES | {"user_uuid": user_uuid, "file_uuid": file_uuid}],
    }

    response = _get(user, entity.id, limit=5, offset=10)

    assert response.status_code == 200
    assert response.json() == {"pending": True, "total": 45, "items": [SCORES]}
    assert user_uuid not in response.text and file_uuid not in response.text
    fake_ai_module_client.get_offer_matches.assert_awaited_once_with(
        company.id, entity.id, limit=5, offset=10, exclude_user_uuids=[APPLICANT]
    )


def test_foreign_offer_returns_404(offer, session, fake_ai_module_client) -> None:
    user, company, _ = offer
    session.scalar.side_effect = [company, None]

    assert _get(user, uuid4()).status_code == 404
    fake_ai_module_client.get_offer_matches.assert_not_awaited()


def test_candidate_has_no_access(offer) -> None:
    user, _, entity = offer
    user.role = UserRole.CANDIDATE

    assert _get(user, entity.id).status_code == 403


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": OFFER_MATCHES_MAX_LIMIT + 1},
        {"offset": -1},
        {"offset": OFFER_MATCHES_MAX_OFFSET + 1},
    ],
)
def test_page_is_checked(offer, params) -> None:
    user, _, entity = offer

    assert _get(user, entity.id, **params).status_code == 422


@pytest.mark.parametrize(
    ("error", "status_code"),
    [(AIServiceResponseError(404, "Offer not found!"), 409), (AIServiceError("down"), 503)],
)
def test_ai_module_errors(offer, fake_ai_module_client, error, status_code) -> None:
    user, _, entity = offer
    fake_ai_module_client.get_offer_matches.side_effect = error

    assert _get(user, entity.id).status_code == status_code
