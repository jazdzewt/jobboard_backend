"""Testy ofert dopasowanych do CV kandydata (``GET /api/offers/matches``)."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.clients.ai_module import AIServiceError, AIServiceResponseError
from app.main import app
from app.models.domain import JobOfferEntity, UserEntity, UserRole
from app.resources.constants import OFFER_MATCHES_MAX_LIMIT
from tests.conftest import bearer, make_user

client = TestClient(app)

URL = "/api/offers/matches"
APPLIED = uuid4()


def _match(offer_id: UUID, score: float) -> dict:
    """Pozycja odpowiedzi ``POST /cvs/{user_uuid}/matches`` modułu AI."""
    return {
        "offer_uuid": str(offer_id),
        "company_uuid": str(uuid4()),
        "title": "Tytuł z modułu AI",
        "final_score": score,
        "required_score": 0.8,
        "required_coverage": 1.0,
        "optional_score": 0.0,
        "optional_coverage": 0.0,
        "shared_categories": ["Marketing"],
        "matched_required": [{"skill": "SQL", "best_cv_skill": "PostgreSQL", "similarity": 0.8}],
        "matched_optional": [],
    }


def _offer() -> JobOfferEntity:
    now = datetime.now(UTC)
    return JobOfferEntity(
        id=uuid4(),
        company_id=uuid4(),
        title="Analityk",
        description="Opis",
        work_mode="remote",
        contract_type="b2b",
        salary_min=1,
        salary_max=2,
        salary_currency="PLN",
        salary_period="month",
        status="active",
        active_from=now,
        expires_at=now + timedelta(days=30),
        created_at=now,
    )


@pytest.fixture
def candidate(session) -> UserEntity:
    """Zalogowany kandydat z aktywnym CV, który aplikował na ofertę ``APPLIED``."""
    user = make_user(UserRole.CANDIDATE, "hash")
    session.get = AsyncMock(return_value=user)
    session.scalar = AsyncMock(return_value=uuid4())
    session.scalars = AsyncMock(return_value=[APPLIED])
    return user


def test_offers_keep_order_and_explain_match(candidate, session, fake_ai_module_client) -> None:
    best, second, hidden = _offer(), _offer(), uuid4()
    fake_ai_module_client.get_cv_matches.return_value = {
        "pending": True,
        "total": 45,
        "matches": [_match(best.id, 0.9), _match(hidden, 0.8), _match(second.id, 0.5)],
    }
    # Baza zwraca oferty w dowolnej kolejności i tylko widoczne.
    result = MagicMock()
    result.all.return_value = [(second, "Firma B"), (best, "Firma A")]
    session.execute = AsyncMock(return_value=result)

    response = client.get(URL, params={"limit": 5, "offset": 10}, headers=bearer(candidate))

    assert response.status_code == 200
    body = response.json()
    assert (body["pending"], body["total"]) == (True, 45)
    assert [item["id"] for item in body["items"]] == [str(best.id), str(second.id)]
    assert body["items"][0]["company_name"] == "Firma A"
    assert body["items"][0]["title"] == "Analityk"
    assert body["items"][0]["match"]["final_score"] == 0.9
    assert body["items"][0]["match"]["matched_required"][0]["best_cv_skill"] == "PostgreSQL"
    fake_ai_module_client.get_cv_matches.assert_awaited_once_with(
        candidate.id, limit=5, offset=10, exclude_offer_uuids=[APPLIED]
    )


def test_no_matches(candidate) -> None:
    response = client.get(URL, headers=bearer(candidate))

    assert response.status_code == 200
    assert response.json() == {"pending": False, "total": 0, "items": []}


def test_without_active_cv_returns_404(candidate, session, fake_ai_module_client) -> None:
    session.scalar.return_value = None

    assert client.get(URL, headers=bearer(candidate)).status_code == 404
    fake_ai_module_client.get_cv_matches.assert_not_awaited()


def test_requires_candidate(candidate) -> None:
    assert client.get(URL).status_code == 401
    candidate.role = UserRole.EMPLOYER
    assert client.get(URL, headers=bearer(candidate)).status_code == 403


@pytest.mark.parametrize("limit", [0, OFFER_MATCHES_MAX_LIMIT + 1])
def test_limit_is_checked(candidate, limit) -> None:
    response = client.get(URL, params={"limit": limit}, headers=bearer(candidate))

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("error", "status_code"),
    [(AIServiceResponseError(404, "Active CV not found!"), 409), (AIServiceError("down"), 503)],
)
def test_ai_module_errors(candidate, fake_ai_module_client, error, status_code) -> None:
    fake_ai_module_client.get_cv_matches.side_effect = error

    assert client.get(URL, headers=bearer(candidate)).status_code == status_code
