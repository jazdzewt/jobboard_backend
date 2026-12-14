"""Testy skryptu przesyłającego kopię pól ofert do modułu AI (bez bazy i modułu AI)."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app import sync_offer_details as sync_module
from app.ai_module_client import AIServiceError, AIServiceResponseError
from app.models.domain import JobOfferEntity


def _offer() -> JobOfferEntity:
    now = datetime.now(UTC)
    return JobOfferEntity(
        id=uuid4(),
        company_id=uuid4(),
        title="Dev",
        description="Opis",
        work_mode="remote",
        city=None,
        contract_type="b2b",
        salary_min=1000,
        salary_max=2000,
        salary_currency="PLN",
        salary_period="month",
        status="active",
        active_from=now,
        expires_at=now + timedelta(days=30),
    )


@pytest.fixture
def ai(monkeypatch) -> MagicMock:
    client = MagicMock()
    client.set_offer_details = AsyncMock()

    @asynccontextmanager
    async def connect():
        yield client

    monkeypatch.setattr(sync_module, "connect_ai_module_client", connect)
    return client


def _db_with_batches(monkeypatch, *batches: list[JobOfferEntity]) -> None:
    db = MagicMock()
    results = []
    for batch in (*batches, []):
        result = MagicMock()
        result.all.return_value = batch
        results.append(result)
    db.scalars = AsyncMock(side_effect=results)

    @asynccontextmanager
    async def session():
        yield db

    monkeypatch.setattr(sync_module, "AsyncSessionLocal", session)


@pytest.mark.asyncio
async def test_sync_sends_full_copy_of_every_offer(monkeypatch, ai) -> None:
    first, second, third = _offer(), _offer(), _offer()
    _db_with_batches(monkeypatch, [first, second], [third])

    assert await sync_module.sync_offer_details() == (3, 0, 0)

    sent = [call.args for call in ai.set_offer_details.await_args_list]
    assert [(company_id, offer_id) for company_id, offer_id, _ in sent] == [
        (first.company_id, first.id),
        (second.company_id, second.id),
        (third.company_id, third.id),
    ]
    assert sent[0][2]["salary_max"] == "2000.00"


@pytest.mark.asyncio
async def test_sync_counts_missing_and_failed_offers(monkeypatch, ai) -> None:
    _db_with_batches(monkeypatch, [_offer(), _offer(), _offer()])
    ai.set_offer_details.side_effect = [
        None,
        AIServiceResponseError(404, "Offer not found!"),
        AIServiceError("timeout"),
    ]

    assert await sync_module.sync_offer_details() == (1, 1, 1)
