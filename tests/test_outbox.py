"""Testy dodawania wpisów do outboxa (``app.services.outbox``)."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.models.domain import OutboxKind
from app.services.outbox import commit_save_guards


@pytest.mark.asyncio
async def test_save_guards_outlive_ai_queue() -> None:
    db = MagicMock(commit=AsyncMock())
    now = datetime.now(UTC)

    await commit_save_guards(db, OutboxKind.CV, uuid4(), uuid4())

    late, early = sorted((c.args[0].available_at for c in db.add.call_args_list), reverse=True)
    assert early < now + timedelta(hours=1)
    # Zadanie może czekać w kolejce modułu AI najwyżej dobę.
    assert late > now + timedelta(hours=24)
    db.commit.assert_awaited_once()
