"""Testy dodawania ofert pracy (``/api/employer/offers/process`` i ``/save``) bez bazy i modułu AI."""

import json
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fakeredis import FakeAsyncRedis
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError

from app.clients.ai_module import AIServiceError, AIServiceResponseError
from app.main import app
from app.models.domain import (
    CompanyApprovalStatus,
    CompanyEntity,
    JobOfferEntity,
    OutboxKind,
    UserEntity,
    UserRole,
)
from app.resources.constants import (
    AI_MODULE_RATE_LIMIT,
    OFFER_DRAFT_TTL_SECONDS,
    OFFER_MAX_DURATION_DAYS,
    OFFER_MAX_START_DELAY_DAYS,
    OFFER_REOPEN_WINDOW_DAYS,
)
from tests.conftest import BLACKLISTED_WORD, bearer, make_user, queued

client = TestClient(app)

URL = "/api/employer/offers"
SAVE_BODY = {
    "job_categories": ["Backend"],
    "skills_required": ["Python", "SQL"],
    "skills_optional": ["Docker"],
    "experience": "3-5",
}


def _body(**overrides) -> dict:
    fields = {
        "title": "Python developer",
        "description": "Praca nad backendem serwisu z ofertami.",
        "work_mode": "hybrid",
        "city": "  kraków",
        "contract_type": "b2b",
        "salary_min": "12000",
        "salary_max": "18000.50",
        "salary_period": "month",
        "expires_at": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
    }
    return fields | overrides


@pytest.fixture
def ai(fake_ai_module_client) -> MagicMock:
    """Atrapa modułu AI, która zwraca szkic atrybutów oferty."""
    fake_ai_module_client.process_offer.return_value = {
        "company_uuid": "ignored",
        "offer_uuid": "ignored",
        "title": "Python developer",
        "job_categories": ["Backend"],
        "skills_required": ["Python"],
        "skills_optional": ["Docker"],
        "experience": None,
    }
    return fake_ai_module_client


@pytest.fixture
def employer(session) -> tuple[UserEntity, CompanyEntity]:
    """Zalogowany pracodawca i jego firma zwracana przez atrapę sesji."""
    user = make_user(UserRole.EMPLOYER, "hash")
    company = CompanyEntity(
        id=uuid4(),
        owner_user_id=user.id,
        name="Firma",
        contact_email="kontakt@firma.pl",
        approval_status=CompanyApprovalStatus.APPROVED,
    )
    session.get = AsyncMock(return_value=user)
    session.scalar = AsyncMock(return_value=company)
    session.add = MagicMock()
    session.flush = AsyncMock()
    return user, company


def _process(user: UserEntity, **overrides):
    return client.post(f"{URL}/process", json=_body(**overrides), headers=bearer(user))


async def _put_draft(redis: FakeAsyncRedis, company_id: UUID, offer_uuid: UUID, **overrides):
    offer = _body(city="Kraków", **overrides)
    await redis.set(
        f"offer_upload:{offer_uuid}",
        json.dumps({"company_id": str(company_id), "offer": offer}),
    )


def _save(user: UserEntity, offer_uuid: UUID, **overrides):
    return client.post(
        f"{URL}/save",
        json={"offer_uuid": str(offer_uuid)} | SAVE_BODY | overrides,
        headers=bearer(user),
    )


@pytest.mark.parametrize("status", ["pending", "rejected"])
def test_company_must_be_approved_to_add_offers(employer, ai, status) -> None:
    user, company = employer
    company.approval_status = CompanyApprovalStatus(status)

    for response in (_process(user), _save(user, uuid4())):
        assert response.status_code == 403
        assert response.json() == {"detail": "Company is not approved!"}
    ai.process_offer.assert_not_awaited()
    ai.save_offer.assert_not_awaited()


# --- /process ---


@pytest.mark.asyncio
async def test_process_sends_to_ai_and_stores_draft(employer, session, ai, fake_redis) -> None:
    user, company = employer

    response = _process(user)

    assert response.status_code == 200
    body = response.json()
    offer_uuid = UUID(body["offer_uuid"])
    assert body == {
        "offer_uuid": str(offer_uuid),
        "title": "Python developer",
        "job_categories": ["Backend"],
        "skills_required": ["Python"],
        "skills_optional": ["Docker"],
        "experience": None,
    }
    ai.process_offer.assert_awaited_once_with(
        company.id, offer_uuid, "Python developer", "Praca nad backendem serwisu z ofertami."
    )

    key = f"offer_upload:{offer_uuid}"
    draft = json.loads(await fake_redis.get(key))
    assert draft["company_id"] == str(company.id)
    assert draft["offer"]["city"] == "Kraków"
    assert draft["offer"]["salary_max"] == "18000.50"
    assert 0 < await fake_redis.ttl(key) <= OFFER_DRAFT_TTL_SECONDS
    # Nic nie trafia do bazy przed /save.
    session.add.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    "overrides",
    [
        {"city": None},
        {"city": "Atlantyda"},
        {"salary_min": "20000", "salary_max": "10000"},
        {"salary_min": "-1"},
        {"salary_min": "1.001"},
        {"salary_currency": "pln"},
        {"work_mode": "moon"},
        {"title": "   "},
        {"expires_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat()},
        {
            "expires_at": (
                datetime.now(UTC) + timedelta(days=OFFER_MAX_DURATION_DAYS + 1)
            ).isoformat()
        },
        {"expires_at": "2030-01-01T12:00:00"},
    ],
)
def test_process_rejects_invalid_data(employer, ai, overrides) -> None:
    user, _ = employer

    assert _process(user, **overrides).status_code == 422
    ai.process_offer.assert_not_awaited()


def _days(days: float) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


# Początek dzisiejszego dnia w strefie klienta (UTC+1); zawsze <= teraz.
_POLISH_TZ = timezone(timedelta(hours=1))
_TODAY_START = datetime.now(_POLISH_TZ).replace(hour=0, minute=0, second=0, microsecond=0)


@pytest.mark.parametrize(
    "overrides",
    [
        {"active_from": _TODAY_START.isoformat()},
        {"active_from": _days(10)},
        {"active_from": _days(60), "expires_at": _days(60 + OFFER_MAX_DURATION_DAYS - 1)},
    ],
)
def test_process_accepts_active_from_from_today(employer, ai, overrides) -> None:
    user, _ = employer

    assert _process(user, **overrides).status_code == 200


@pytest.mark.parametrize(
    "overrides",
    [
        {"active_from": (_TODAY_START - timedelta(minutes=1)).isoformat()},
        {"active_from": _days(-3)},
        {"active_from": _days(OFFER_MAX_START_DELAY_DAYS + 1), "expires_at": _days(100)},
        {"active_from": _days(10), "expires_at": _days(5)},
        {"active_from": _days(10), "expires_at": _days(10 + OFFER_MAX_DURATION_DAYS + 1)},
        {"active_from": "2030-01-01T12:00:00"},
    ],
)
def test_process_rejects_invalid_active_from(employer, ai, overrides) -> None:
    user, _ = employer

    assert _process(user, **overrides).status_code == 422
    ai.process_offer.assert_not_awaited()


def test_process_remote_offer_without_city(employer, ai) -> None:
    user, _ = employer

    assert _process(user, work_mode="remote", city=None).status_code == 200


@pytest.mark.parametrize("field", ["title", "description"])
def test_process_rejects_blacklisted_word(employer, ai, field) -> None:
    user, _ = employer

    response = _process(user, **{field: f"Oferta ({BLACKLISTED_WORD})."})

    assert response.status_code == 422
    ai.process_offer.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_rejected_by_ai_passes_error_and_stores_nothing(
    employer, ai, fake_redis
) -> None:
    user, _ = employer
    ai.process_offer.side_effect = AIServiceResponseError(422, "Inappropriate content!")

    response = _process(user)

    assert response.status_code == 422
    assert response.json() == {"detail": "Inappropriate content!"}
    assert await fake_redis.keys("offer_upload:*") == []


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (AIServiceError("connection refused"), 503),
        (AIServiceResponseError(500, "Internal Server Error"), 502),
    ],
)
def test_process_ai_failure(employer, ai, error, status) -> None:
    user, _ = employer
    ai.process_offer.side_effect = error

    assert _process(user).status_code == status


def test_process_without_company_returns_404(employer, session, ai) -> None:
    user, _ = employer
    session.scalar = AsyncMock(return_value=None)

    assert _process(user).status_code == 404
    ai.process_offer.assert_not_awaited()


def test_process_rate_limit(employer, ai) -> None:
    user, _ = employer

    for _ in range(AI_MODULE_RATE_LIMIT):
        assert _process(user).status_code == 200

    assert _process(user).status_code == 429


def test_process_as_candidate_returns_403(session, ai) -> None:
    user = make_user(UserRole.CANDIDATE, "hash")
    session.get = AsyncMock(return_value=user)

    assert _process(user).status_code == 403
    ai.process_offer.assert_not_awaited()


def test_process_without_token_returns_401(ai) -> None:
    assert client.post(f"{URL}/process", json=_body()).status_code == 401


# --- /save ---


@pytest.mark.asyncio
async def test_save_confirms_in_ai_and_saves_active_offer(
    employer, session, ai, fake_redis
) -> None:
    user, company = employer
    offer_uuid = uuid4()
    await _put_draft(fake_redis, company.id, offer_uuid)

    response = _save(user, offer_uuid)

    assert response.status_code == 200
    offer = session.add.call_args.args[0]
    ai.save_offer.assert_awaited_once_with(
        company.id,
        offer_uuid,
        ["Backend"],
        ["Python", "SQL"],
        ["Docker"],
        "3-5",
        offer.active_from,
        offer.expires_at,
        {
            "work_mode": "hybrid",
            "city": "Kraków",
            "contract_type": "b2b",
            "salary_min": "12000.00",
            "salary_max": "18000.50",
            "salary_period": "month",
            "salary_currency": "PLN",
        },
    )
    assert isinstance(offer, JobOfferEntity)
    assert offer.id == offer_uuid
    assert offer.company_id == company.id
    assert offer.status == "active"
    assert queued(session) == [(OutboxKind.OFFER, offer_uuid, company.id, True)] * 2
    assert session.commit.await_count == 2  # strażnicy, potem oferta

    body = response.json()
    assert body["id"] == str(offer_uuid)
    assert body["company_id"] == str(company.id)
    assert body["city"] == "Kraków"
    assert body["salary_currency"] == "PLN"
    assert body["status"] == "active"
    assert await fake_redis.get(f"offer_upload:{offer_uuid}") is None


@pytest.mark.asyncio
async def test_save_without_experience(employer, ai, fake_redis) -> None:
    user, company = employer
    offer_uuid = uuid4()
    await _put_draft(fake_redis, company.id, offer_uuid)

    assert _save(user, offer_uuid, experience=None).status_code == 200
    assert ai.save_offer.call_args.args[5] is None


@pytest.mark.asyncio
async def test_save_without_active_from_starts_now(employer, session, ai, fake_redis) -> None:
    user, company = employer
    offer_uuid = uuid4()
    await _put_draft(fake_redis, company.id, offer_uuid)
    before = datetime.now(UTC)

    response = _save(user, offer_uuid)

    assert response.status_code == 200
    offer = session.add.call_args.args[0]
    assert before <= offer.active_from <= datetime.now(UTC)
    assert datetime.fromisoformat(response.json()["active_from"]) == offer.active_from


@pytest.mark.asyncio
async def test_save_keeps_planned_active_from(employer, session, ai, fake_redis) -> None:
    user, company = employer
    offer_uuid = uuid4()
    active_from = datetime.now(UTC) + timedelta(days=7)
    await _put_draft(fake_redis, company.id, offer_uuid, active_from=active_from.isoformat())

    assert _save(user, offer_uuid).status_code == 200
    assert session.add.call_args.args[0].active_from == active_from
    # Moduł AI dostaje ten sam okres publikacji.
    assert ai.save_offer.call_args.args[6] == active_from


def test_save_without_draft_returns_404(employer, session, ai) -> None:
    user, _ = employer

    assert _save(user, uuid4()).status_code == 404
    ai.save_offer.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_save_draft_of_other_company_returns_404(employer, session, ai, fake_redis) -> None:
    user, _ = employer
    offer_uuid = uuid4()
    await _put_draft(fake_redis, uuid4(), offer_uuid)

    assert _save(user, offer_uuid).status_code == 404
    ai.save_offer.assert_not_awaited()


@pytest.mark.asyncio
async def test_save_expired_draft_data_returns_422(employer, session, ai, fake_redis) -> None:
    user, company = employer
    offer_uuid = uuid4()
    await _put_draft(
        fake_redis,
        company.id,
        offer_uuid,
        expires_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
    )

    response = _save(user, offer_uuid)

    assert response.status_code == 422
    assert "expires_at" in response.json()["detail"]
    ai.save_offer.assert_not_awaited()
    session.add.assert_not_called()


@pytest.mark.asyncio
async def test_save_rejected_by_ai_rolls_back(employer, session, ai, fake_redis) -> None:
    user, company = employer
    offer_uuid = uuid4()
    await _put_draft(fake_redis, company.id, offer_uuid)
    ai.save_offer.side_effect = AIServiceResponseError(422, "Wrong experience format!")

    response = _save(user, offer_uuid, experience="10+")

    assert response.status_code == 422
    assert response.json() == {"detail": "Wrong experience format!"}
    session.rollback.assert_awaited_once()
    session.commit.assert_awaited_once()  # tylko strażnik
    # Szkic zostaje, więc pracodawca może poprawić atrybuty i spróbować ponownie.
    assert await fake_redis.get(f"offer_upload:{offer_uuid}") is not None


@pytest.mark.asyncio
async def test_save_when_ai_down_returns_503(employer, session, ai, fake_redis) -> None:
    user, company = employer
    offer_uuid = uuid4()
    await _put_draft(fake_redis, company.id, offer_uuid)
    ai.save_offer.side_effect = AIServiceError("timeout")

    assert _save(user, offer_uuid).status_code == 503
    session.rollback.assert_awaited_once()
    session.commit.assert_awaited_once()  # tylko strażnik


@pytest.mark.asyncio
async def test_save_already_saved_returns_409(employer, session, ai, fake_redis) -> None:
    user, company = employer
    offer_uuid = uuid4()
    await _put_draft(fake_redis, company.id, offer_uuid)
    session.flush.side_effect = IntegrityError("INSERT", {}, Exception("duplicate key"))

    assert _save(user, offer_uuid).status_code == 409
    ai.save_offer.assert_not_awaited()


@pytest.mark.asyncio
async def test_save_leaves_guard_when_commit_fails(employer, session, ai, fake_redis) -> None:
    user, company = employer
    offer_uuid = uuid4()
    await _put_draft(fake_redis, company.id, offer_uuid)
    error = OperationalError("COMMIT", {}, Exception("connection lost"))
    committed_before_ai: list = []
    ai.save_offer.side_effect = lambda *_: committed_before_ai.extend(queued(session))
    session.commit.side_effect = [None, error]

    with pytest.raises(OperationalError):
        _save(user, offer_uuid)

    # Strażnicy byli zatwierdzeni, zanim moduł AI dostał ofertę.
    assert committed_before_ai == [(OutboxKind.OFFER, offer_uuid, company.id, True)] * 2


@pytest.mark.asyncio
async def test_save_already_accepted_by_ai_is_saved(employer, session, ai, fake_redis) -> None:
    """Ponowienie po /save, które moduł AI przyjął, ale backend nie zapisał."""
    user, company = employer
    offer_uuid = uuid4()
    await _put_draft(fake_redis, company.id, offer_uuid)
    ai.save_offer.side_effect = AIServiceResponseError(409, "Offer already exists!")

    assert _save(user, offer_uuid).status_code == 200
    assert session.commit.await_count == 2


@pytest.mark.asyncio
async def test_save_too_many_skills_returns_422(employer, ai, fake_redis) -> None:
    user, company = employer
    offer_uuid = uuid4()
    await _put_draft(fake_redis, company.id, offer_uuid)

    response = _save(user, offer_uuid, skills_required=[f"s{i}" for i in range(51)])

    assert response.status_code == 422
    ai.save_offer.assert_not_awaited()


def test_save_shares_rate_limit_with_process(employer, ai) -> None:
    user, _ = employer

    for _ in range(AI_MODULE_RATE_LIMIT):
        assert _process(user).status_code == 200

    assert _save(user, uuid4()).status_code == 429
    ai.save_offer.assert_not_awaited()


def test_save_as_candidate_returns_403(session, ai) -> None:
    user = make_user(UserRole.CANDIDATE, "hash")
    session.get = AsyncMock(return_value=user)

    assert _save(user, uuid4()).status_code == 403
    ai.save_offer.assert_not_awaited()


def test_cvs_and_offers_share_ai_rate_limit(employer, ai) -> None:
    user, _ = employer

    for _ in range(AI_MODULE_RATE_LIMIT):
        assert _process(user).status_code == 200

    candidate = make_user(UserRole.CANDIDATE, "hash")
    response = client.post(
        "/api/cvs/save",
        json={"file_uuid": str(uuid4()), "job_categories": [], "skills": [], "experience": "0"},
        headers=bearer(candidate),
    )
    assert response.status_code == 429


# --- usuwanie ---


def _deleted(session: MagicMock, value) -> None:
    """Wynik ``DELETE ... RETURNING``: ``value`` albo ``None``, gdy nic nie usunięto."""
    result = MagicMock()
    result.scalar_one_or_none.return_value = value
    session.execute = AsyncMock(return_value=result)


def _delete_offer(user: UserEntity, offer_id: UUID):
    return client.delete(f"{URL}/delete/{offer_id}", headers=bearer(user))


def test_delete_offer_removes_from_db_and_queues_ai(employer, session, ai) -> None:
    user, company = employer
    offer_id = uuid4()
    _deleted(session, offer_id)

    response = _delete_offer(user, offer_id)

    assert response.status_code == 200
    statement = session.execute.call_args.args[0]
    assert str(statement).startswith("DELETE FROM job_offers")
    params = statement.compile().params.values()
    assert offer_id in params
    assert company.id in params
    assert queued(session) == [(OutboxKind.OFFER, offer_id, company.id, False)]
    session.commit.assert_awaited_once()
    # Robi to outbox, więc ofertę da się usunąć także bez modułu AI.
    ai.delete_offer.assert_not_awaited()


def test_delete_offer_not_found_returns_404(employer, session, ai) -> None:
    user, _ = employer
    _deleted(session, None)

    assert _delete_offer(user, uuid4()).status_code == 404
    assert queued(session) == []
    session.commit.assert_not_awaited()


def test_delete_offer_without_company_returns_404(employer, session, ai) -> None:
    user, _ = employer
    session.scalar = AsyncMock(return_value=None)

    assert _delete_offer(user, uuid4()).status_code == 404
    assert queued(session) == []


def test_delete_offer_as_candidate_returns_403(session, ai) -> None:
    user = make_user(UserRole.CANDIDATE, "hash")
    session.get = AsyncMock(return_value=user)

    assert _delete_offer(user, uuid4()).status_code == 403
    assert queued(session) == []


# --- zamykanie ---


def _saved_offer(company: CompanyEntity, **overrides) -> JobOfferEntity:
    now = datetime.now(UTC)
    fields = {
        "id": uuid4(),
        "company_id": company.id,
        "title": "Python developer",
        "description": "Opis",
        "work_mode": "remote",
        "city": None,
        "contract_type": "b2b",
        "salary_min": 1000,
        "salary_max": 2000,
        "salary_currency": "PLN",
        "salary_period": "month",
        "status": "active",
        "active_from": now,
        "expires_at": now + timedelta(days=30),
        "created_at": now,
    }
    return JobOfferEntity(**(fields | overrides))


def _with_offer(session: MagicMock, company: CompanyEntity, offer: JobOfferEntity | None) -> None:
    """Pierwsze ``scalar`` zwraca firmę (``get_own_company``), drugie ofertę."""
    session.scalar = AsyncMock(side_effect=[company, offer])


def _close(user: UserEntity, offer_id: UUID):
    return client.put(f"{URL}/close/{offer_id}", headers=bearer(user))


def test_close_offer_closes_and_queues_ai(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)

    response = _close(user, offer.id)

    assert response.status_code == 200
    assert response.json()["status"] == "closed"
    assert offer.status == "closed"
    assert queued(session) == [(OutboxKind.OFFER, offer.id, company.id, False)]
    session.commit.assert_awaited_once()
    ai.set_offer_inactive.assert_not_awaited()


def test_close_offer_not_found_returns_404(employer, session, ai) -> None:
    user, company = employer
    _with_offer(session, company, None)

    assert _close(user, uuid4()).status_code == 404
    assert queued(session) == []


def test_close_already_closed_offer_changes_nothing(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company, status="closed")
    _with_offer(session, company, offer)

    response = _close(user, offer.id)

    assert response.status_code == 200
    assert queued(session) == []
    session.commit.assert_not_awaited()


def test_close_offer_as_candidate_returns_403(session, ai) -> None:
    user = make_user(UserRole.CANDIDATE, "hash")
    session.get = AsyncMock(return_value=user)

    assert _close(user, uuid4()).status_code == 403
    assert queued(session) == []


# --- przedłużanie ---


def _extend(user: UserEntity, offer_id: UUID, expires_at: datetime):
    return client.put(
        f"{URL}/extend/{offer_id}",
        json={"expires_at": expires_at.isoformat()},
        headers=bearer(user),
    )


def _at(days: float) -> datetime:
    return datetime.now(UTC) + timedelta(days=days)


def test_extend_offer_sets_new_end_and_queues_ai(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company, expires_at=_at(5))
    _with_offer(session, company, offer)
    new_end = _at(40)

    response = _extend(user, offer.id, new_end)

    assert response.status_code == 200
    assert offer.expires_at == new_end
    assert datetime.fromisoformat(response.json()["expires_at"]) == new_end
    assert queued(session) == [(OutboxKind.OFFER, offer.id, company.id, False)]
    session.commit.assert_awaited_once()
    ai.set_offer_period.assert_not_awaited()


def test_extend_reopens_recently_expired_offer(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company, active_from=_at(-40), expires_at=_at(-3))
    _with_offer(session, company, offer)

    assert _extend(user, offer.id, _at(30)).status_code == 200
    assert queued(session) == [(OutboxKind.OFFER, offer.id, company.id, False)]


def test_extend_offer_expired_too_long_ago_returns_409(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(
        company, active_from=_at(-90), expires_at=_at(-OFFER_REOPEN_WINDOW_DAYS - 1)
    )
    _with_offer(session, company, offer)

    assert _extend(user, offer.id, _at(30)).status_code == 409
    assert queued(session) == []


def test_extend_closed_offer_returns_409(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company, status="closed")
    _with_offer(session, company, offer)

    assert _extend(user, offer.id, _at(60)).status_code == 409
    assert queued(session) == []


@pytest.mark.parametrize(
    ("current_end", "new_end"),
    [
        (10, 5),  # wcześniej niż obecny koniec
        (-3, -1),  # wznowienie, ale nowa data też w przeszłości
        (10, OFFER_MAX_DURATION_DAYS + 1),  # za daleko od teraz
    ],
)
def test_extend_offer_rejects_invalid_date(employer, session, ai, current_end, new_end) -> None:
    user, company = employer
    offer = _saved_offer(company, active_from=_at(-30), expires_at=_at(current_end))
    _with_offer(session, company, offer)

    assert _extend(user, offer.id, _at(new_end)).status_code == 422
    assert queued(session) == []


def test_extend_offer_to_same_end_returns_422(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)

    assert _extend(user, offer.id, offer.expires_at).status_code == 422
    assert queued(session) == []


def test_extend_offer_without_timezone_returns_422(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)

    response = client.put(
        f"{URL}/extend/{offer.id}", json={"expires_at": "2030-01-01T12:00:00"}, headers=bearer(user)
    )

    assert response.status_code == 422


def test_extend_offer_not_found_returns_404(employer, session, ai) -> None:
    user, company = employer
    _with_offer(session, company, None)

    assert _extend(user, uuid4(), _at(30)).status_code == 404


# --- szczegóły i edycja ---

OFFER_ATTRIBUTES = {
    "company_uuid": "ignored",
    "offer_uuid": "ignored",
    "title": "Python developer",
    "description": "Opis",
    "job_categories": ["Backend"],
    "skills_required": ["Python"],
    "skills_optional": ["Docker"],
    "experience": "3-5",
}


def _patch(user: UserEntity, offer_id: UUID, **changes):
    return client.patch(f"{URL}/attributes/{offer_id}", json=changes, headers=bearer(user))


def test_get_offer_returns_db_fields_and_ai_attributes(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)
    ai.get_offer_attributes.return_value = OFFER_ATTRIBUTES

    response = client.get(f"{URL}/attributes/{offer.id}", headers=bearer(user))

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(offer.id)
    assert body["salary_max"] == "2000"
    assert body["skills_required"] == ["Python"]
    assert body["experience"] == "3-5"
    ai.get_offer_attributes.assert_awaited_once_with(company.id, offer.id)


def test_get_offer_not_yet_in_ai_returns_409(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)
    ai.get_offer_attributes.side_effect = AIServiceResponseError(404, "Offer not found!")

    response = client.get(f"{URL}/attributes/{offer.id}", headers=bearer(user))

    assert response.status_code == 409


def test_offer_save_status(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)
    ai.get_offer_save_status.return_value = {"offer_uuid": str(offer.id), "status": "processing"}

    response = client.get(f"{URL}/save-status/{offer.id}", headers=bearer(user))

    assert response.status_code == 200
    assert response.json() == {"id": str(offer.id), "save_status": "processing"}
    ai.get_offer_save_status.assert_called_once_with(offer.id)


def test_save_status_of_offer_lost_by_ai_is_failed(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)
    ai.get_offer_save_status.side_effect = AIServiceResponseError(404, "Save job not found!")

    response = client.get(f"{URL}/save-status/{offer.id}", headers=bearer(user))

    assert response.status_code == 200
    assert response.json()["save_status"] == "failed"


def test_save_status_of_unknown_offer_returns_404(employer, session, ai) -> None:
    user, company = employer
    _with_offer(session, company, None)

    response = client.get(f"{URL}/save-status/{uuid4()}", headers=bearer(user))

    assert response.status_code == 404
    ai.get_offer_save_status.assert_not_called()


def test_update_offer_db_only_fields_do_not_change_ai(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)
    ai.get_offer_attributes.return_value = OFFER_ATTRIBUTES

    response = _patch(user, offer.id, salary_max="5000", contract_type="uop")

    assert response.status_code == 200
    assert offer.salary_max == 5000
    assert offer.contract_type == "uop"
    ai.update_offer_attributes.assert_not_awaited()
    session.commit.assert_awaited_once()


def test_update_offer_sends_text_and_attributes_to_ai(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)
    ai.update_offer_attributes.return_value = OFFER_ATTRIBUTES | {"title": "Go developer"}

    response = _patch(user, offer.id, title="Go developer", skills_required=["Go"], experience=None)

    assert response.status_code == 200
    assert offer.title == "Go developer"
    ai.update_offer_attributes.assert_awaited_once_with(
        company.id,
        offer.id,
        {"title": "Go developer", "skills_required": ["Go"], "experience": None},
    )
    # Strażnik zatwierdzony przed zmianą w module AI, drugi wpis razem z ofertą.
    assert queued(session) == [
        (OutboxKind.OFFER, offer.id, company.id, True),
        (OutboxKind.OFFER, offer.id, company.id, False),
    ]
    assert session.commit.await_count == 2


def test_update_offer_to_remote_can_clear_city(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company, work_mode="office", city="Kraków")
    _with_offer(session, company, offer)

    assert _patch(user, offer.id, work_mode="remote", city=None).status_code == 200
    assert offer.city is None


@pytest.mark.parametrize(
    "changes",
    [
        {"salary_min": "3000"},  # większe niż obecne salary_max (2000)
        {"work_mode": "office"},  # oferta bez miasta przestaje być zdalna
    ],
)
def test_update_offer_rejects_inconsistent_result(employer, session, ai, changes) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)

    assert _patch(user, offer.id, **changes).status_code == 422
    session.rollback.assert_awaited_once()
    session.commit.assert_not_awaited()
    ai.update_offer_attributes.assert_not_awaited()


@pytest.mark.parametrize(
    "changes",
    [
        {"title": None},
        {"salary_min": None},
        {"skills_required": None},
        {"city": "Atlantyda"},
        {"title": f"Oferta {BLACKLISTED_WORD}"},
    ],
)
def test_update_offer_rejects_invalid_fields(employer, session, ai, changes) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)

    assert _patch(user, offer.id, **changes).status_code == 422
    session.commit.assert_not_awaited()


def test_update_offer_rejected_by_ai_keeps_offer(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)
    ai.update_offer_attributes.side_effect = AIServiceResponseError(422, "Inappropriate content!")

    response = _patch(user, offer.id, description="Nowy opis")

    assert response.status_code == 422
    assert response.json() == {"detail": "Inappropriate content!"}
    session.rollback.assert_awaited_once()
    session.commit.assert_awaited_once()  # tylko strażnik


def test_update_offer_when_ai_down_returns_503(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)
    ai.update_offer_attributes.side_effect = AIServiceError("connection refused")

    assert _patch(user, offer.id, title="Nowy").status_code == 503
    session.rollback.assert_awaited_once()


def test_update_offer_not_found_returns_404(employer, session, ai) -> None:
    user, company = employer
    _with_offer(session, company, None)

    assert _patch(user, uuid4(), title="Nowy").status_code == 404
    ai.update_offer_attributes.assert_not_awaited()


def test_extend_scheduled_offer_counts_limit_from_its_start(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company, active_from=_at(60), expires_at=_at(70))
    _with_offer(session, company, offer)

    # 140 dni od teraz, ale 80 od startu publikacji.
    assert _extend(user, offer.id, _at(140)).status_code == 200


# --- przesuwanie active_from ---


def test_update_moves_start_of_scheduled_offer(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company, active_from=_at(5), expires_at=_at(30))
    _with_offer(session, company, offer)
    new_start = _at(10)

    response = _patch(user, offer.id, active_from=new_start.isoformat())

    assert response.status_code == 200
    assert offer.active_from == new_start
    assert queued(session) == [(OutboxKind.OFFER, offer.id, company.id, False)]
    ai.update_offer_attributes.assert_not_awaited()
    session.commit.assert_awaited_once()


def test_update_active_from_of_published_offer_returns_409(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company, active_from=_at(-1), expires_at=_at(30))
    _with_offer(session, company, offer)

    assert _patch(user, offer.id, active_from=_at(3).isoformat()).status_code == 409
    assert queued(session) == []
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    "new_start",
    [
        -2,  # w przeszłości
        OFFER_MAX_START_DELAY_DAYS + 1,  # za daleko
        35,  # po obecnym expires_at
    ],
)
def test_update_rejects_invalid_active_from(employer, session, ai, new_start) -> None:
    user, company = employer
    offer = _saved_offer(company, active_from=_at(5), expires_at=_at(30))
    _with_offer(session, company, offer)

    assert _patch(user, offer.id, active_from=_at(new_start).isoformat()).status_code == 422
    assert queued(session) == []


def test_update_active_from_rejects_too_long_publication(employer, session, ai) -> None:
    user, company = employer
    # Przesunięcie startu na jutro wydłużyłoby publikację do ~99 dni.
    offer = _saved_offer(company, active_from=_at(20), expires_at=_at(100))
    _with_offer(session, company, offer)

    response = _patch(user, offer.id, active_from=_at(1).isoformat())

    assert response.status_code == 422
    assert "/extend" in response.json()["detail"]


def test_update_active_from_null_returns_422(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company, active_from=_at(5))
    _with_offer(session, company, offer)

    assert _patch(user, offer.id, active_from=None).status_code == 422


# --- outbox przy edycji ---


def test_update_offer_db_fields_queue_ai(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)

    assert _patch(user, offer.id, city="Gdańsk", work_mode="office").status_code == 200

    assert queued(session) == [(OutboxKind.OFFER, offer.id, company.id, False)]
    ai.update_offer_attributes.assert_not_awaited()


def test_update_offer_ai_only_attributes_queue_nothing(employer, session, ai) -> None:
    """Skille są tylko w module AI, więc nie ma czego z nim uzgadniać."""
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)

    assert _patch(user, offer.id, skills_required=["Go"]).status_code == 200
    ai.update_offer_attributes.assert_awaited_once()
    assert queued(session) == []


def test_update_offer_guard_commit_does_not_save_changes(employer, session, ai) -> None:
    user, company = employer
    offer = _saved_offer(company)
    _with_offer(session, company, offer)
    titles: list[str] = []
    session.commit.side_effect = lambda: titles.append(offer.title)

    assert _patch(user, offer.id, title="Nowy").status_code == 200
    assert titles == ["Python developer", "Nowy"]


# --- lista własnych ofert ---


def _list_offers(user: UserEntity, **params):
    return client.get(URL, params=params, headers=bearer(user))


def _with_offer_rows(session: MagicMock, company: CompanyEntity, total: int, rows: list) -> None:
    """``scalar`` zwraca firmę i liczbę ofert, ``execute`` oferty z licznikami aplikacji."""
    session.scalar = AsyncMock(side_effect=[company, total])
    result = MagicMock()
    result.all.return_value = rows
    session.execute = AsyncMock(return_value=result)


def test_list_offers_returns_offers_with_application_counts(employer, session) -> None:
    user, company = employer
    now = datetime.now(UTC)
    visible = _saved_offer(company)
    expired = _saved_offer(
        company, active_from=now - timedelta(days=40), expires_at=now - timedelta(days=1)
    )
    planned = _saved_offer(
        company, active_from=now + timedelta(days=1), expires_at=now + timedelta(days=30)
    )
    closed = _saved_offer(company, status="closed")
    _with_offer_rows(
        session, company, 4, [(visible, 5, 2), (expired, 1, 0), (planned, 0, 0), (closed, 3, 1)]
    )

    response = _list_offers(user)

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 4
    assert [item["id"] for item in body["items"]] == [
        str(offer.id) for offer in (visible, expired, planned, closed)
    ]
    assert [item["is_visible"] for item in body["items"]] == [True, False, False, False]
    assert [item["applications_count"] for item in body["items"]] == [5, 1, 0, 3]
    assert [item["new_applications_count"] for item in body["items"]] == [2, 0, 0, 1]
    assert "description" not in body["items"][0]


def test_list_offers_query_counts_new_applications_and_filters_status(employer, session) -> None:
    user, company = employer
    _with_offer_rows(session, company, 0, [])

    response = _list_offers(user, status="closed", limit=5, offset=10)

    assert response.status_code == 200
    assert response.json() == {"total": 0, "items": []}
    statement = session.execute.await_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "LEFT OUTER JOIN applications" in sql
    assert "FILTER (WHERE applications.status" in sql
    assert "job_offers.company_id" in sql and "job_offers.status" in sql
    params = statement.compile(dialect=postgresql.dialect()).params
    assert company.id in params.values()
    assert "closed" in [str(value) for value in params.values()]
    assert statement._limit == 5 and statement._offset == 10


def test_list_offers_without_company_returns_404(employer, session) -> None:
    user, _ = employer
    session.scalar = AsyncMock(return_value=None)

    assert _list_offers(user).status_code == 404


@pytest.mark.parametrize("params", [{"limit": 0}, {"offset": -1}, {"status": "expired"}])
def test_list_offers_rejects_invalid_params(employer, params) -> None:
    user, _ = employer

    assert _list_offers(user, **params).status_code == 422


def test_list_offers_as_candidate_returns_403(session) -> None:
    user = make_user(UserRole.CANDIDATE, "hash")
    session.get = AsyncMock(return_value=user)

    assert _list_offers(user).status_code == 403
