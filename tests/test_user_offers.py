"""Testy publicznego wyszukiwania i podglądu ofert (``/api/offers``) bez bazy i modułu AI."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.clients.ai_module import AIServiceError, AIServiceResponseError
from app.main import app
from app.models.domain import JobOfferEntity, UserEntity, UserRole
from tests.conftest import bearer, make_user

client = TestClient(app)

URL = "/api/offers"


@pytest.fixture
def candidate(session) -> UserEntity:
    user = make_user(UserRole.CANDIDATE, "hash")
    session.get = AsyncMock(return_value=user)
    return user


def _offer(**overrides) -> JobOfferEntity:
    now = datetime.now(UTC)
    fields = {
        "id": uuid4(),
        "company_id": uuid4(),
        "title": "Python developer",
        "description": "Opis",
        "work_mode": "hybrid",
        "city": "Kraków",
        "contract_type": "b2b",
        "salary_min": 10000,
        "salary_max": 15000,
        "salary_currency": "PLN",
        "salary_period": "month",
        "status": "active",
        "active_from": now - timedelta(days=1),
        "expires_at": now + timedelta(days=30),
        "created_at": now,
    }
    return JobOfferEntity(**(fields | overrides))


def _hit(offer: JobOfferEntity, **overrides) -> dict:
    return {
        "offer_uuid": str(offer.id),
        "company_uuid": str(offer.company_id),
        "title": offer.title,
        "job_categories": ["Backend"],
        "skills_required": ["Python"],
        "experience": "3-5",
    } | overrides


def _db_rows(session: MagicMock, rows: list) -> None:
    result = MagicMock()
    result.all.return_value = rows
    result.first.return_value = rows[0] if rows else None
    session.execute = AsyncMock(return_value=result)


def _sql(session: MagicMock) -> str:
    statement = session.execute.call_args.args[0]
    return str(statement.compile(compile_kwargs={"literal_binds": True}))


def _search(**params):
    return client.get(f"{URL}/search", params=params)


def _ai_page(offers: list[JobOfferEntity], total: int | None = None, **overrides) -> dict:
    return {
        "total": len(offers) if total is None else total,
        "items": [_hit(offer, **overrides) for offer in offers],
    }


# --- wyszukiwanie (publiczne) ---


def test_search_returns_page_in_ai_order_with_total(session, fake_ai_module_client) -> None:
    first, second = _offer(title="Pierwsza"), _offer(title="Druga")
    fake_ai_module_client.search_offers.return_value = _ai_page([first, second], total=57)
    # Baza zwraca wiersze w innej kolejności niż wyszukiwarka.
    _db_rows(session, [(second, "Firma B"), (first, "Firma A")])

    response = _search()

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 57
    assert [item["title"] for item in body["items"]] == ["Pierwsza", "Druga"]
    assert body["items"][0]["company_name"] == "Firma A"
    assert body["items"][0]["skills_required"] == ["Python"]
    assert body["items"][0]["salary_max"] == "15000"


def test_search_sends_all_filters_and_paging_to_ai(session, fake_ai_module_client) -> None:
    fake_ai_module_client.search_offers.return_value = _ai_page([])

    response = _search(
        skills=["python", "sql"],
        categories=["Backend"],
        experience="3-5",
        work_mode=["hybrid", "remote"],
        city="kraków",
        contract_type=["b2b"],
        salary_min="12000",
        salary_period="month",
        salary_currency="PLN",
        limit=10,
        offset=30,
    )

    assert response.status_code == 200
    fake_ai_module_client.search_offers.assert_awaited_once_with(
        {
            "skills": ["python", "sql"],
            "categories": ["Backend"],
            "experience": "3-5",
            "work_mode": ["hybrid", "remote"],
            "city": "Kraków",
            "contract_type": ["b2b"],
            "salary_min": "12000",
            "salary_period": "month",
            "salary_currency": "PLN",
        },
        limit=10,
        offset=30,
    )


def test_search_without_ai_hits_skips_database(session, fake_ai_module_client) -> None:
    fake_ai_module_client.search_offers.return_value = _ai_page([], total=0)

    response = _search()

    assert response.json() == {"total": 0, "items": []}
    session.execute.assert_not_awaited()


def test_search_rechecks_visibility_in_backend(session, fake_ai_module_client) -> None:
    visible, closed = _offer(), _offer()
    fake_ai_module_client.search_offers.return_value = _ai_page([visible, closed])
    # Baza nie zwraca oferty, którą uznaje za niewidoczną (np. zamkniętej lokalnie).
    _db_rows(session, [(visible, "Firma")])

    body = _search().json()

    assert [item["id"] for item in body["items"]] == [str(visible.id)]
    sql = _sql(session)
    assert "job_offers.status = 'active'" in sql
    assert "job_offers.active_from <=" in sql
    assert "job_offers.expires_at >" in sql


@pytest.mark.parametrize(
    "params",
    [
        {"salary_min": "5000"},  # bez salary_period
        {"city": "Atlantyda"},
        {"work_mode": "moon"},
        {"limit": 0},
        {"offset": 10_001},
        {"unknown": "x"},
    ],
)
def test_search_rejects_invalid_filters(fake_ai_module_client, params) -> None:
    assert _search(**params).status_code == 422
    fake_ai_module_client.search_offers.assert_not_awaited()


def test_search_passes_ai_validation_error(fake_ai_module_client) -> None:
    fake_ai_module_client.search_offers.side_effect = AIServiceResponseError(
        422, "Wrong job category format!"
    )

    response = _search(categories=["Kosmonauta"])

    assert response.status_code == 422
    assert response.json() == {"detail": "Wrong job category format!"}


def test_search_when_ai_down_returns_503(fake_ai_module_client) -> None:
    fake_ai_module_client.search_offers.side_effect = AIServiceError("connection refused")

    assert _search().status_code == 503


# --- podgląd ---


def test_get_offer_returns_details_with_ai_attributes(candidate, session, fake_ai_module_client):
    offer = _offer()
    _db_rows(session, [(offer, "Firma")])
    fake_ai_module_client.get_offer_attributes.return_value = {
        "job_categories": ["Backend"],
        "skills_required": ["Python"],
        "skills_optional": ["Docker"],
        "experience": None,
    }

    response = client.get(f"{URL}/{offer.id}", headers=bearer(candidate))

    assert response.status_code == 200
    body = response.json()
    assert body["description"] == "Opis"
    assert body["company_name"] == "Firma"
    assert body["skills_optional"] == ["Docker"]
    assert body["experience"] is None
    fake_ai_module_client.get_offer_attributes.assert_awaited_once_with(offer.company_id, offer.id)
    assert "job_offers.expires_at >" in _sql(session)


def test_get_invisible_offer_returns_404(candidate, session, fake_ai_module_client) -> None:
    _db_rows(session, [])

    response = client.get(f"{URL}/{uuid4()}", headers=bearer(candidate))

    assert response.status_code == 404
    fake_ai_module_client.get_offer_attributes.assert_not_awaited()


def test_get_offer_is_public(session, fake_ai_module_client) -> None:
    offer = _offer()
    _db_rows(session, [(offer, "Firma")])

    assert client.get(f"{URL}/{offer.id}").status_code == 200
