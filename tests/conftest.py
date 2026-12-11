"""Wspólne fixture'y testów: atrapa sesji bazy danych podpinana pod ``get_db``."""

from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.database import get_db
from app.main import app
from app.models.domain import CompanyEntity, UserEntity


def _fake_session(email_taken: bool) -> MagicMock:
    """Sesja, która nic nie zapisuje; ``refresh`` uzupełnia pola nadawane przez bazę."""
    session = MagicMock()
    session.scalar = AsyncMock(return_value=email_taken)
    session.commit = AsyncMock()
    session.rollback = AsyncMock()

    async def refresh(entity):
        if isinstance(entity, (UserEntity, CompanyEntity)) and entity.id is None:
            entity.id = uuid4()
        if isinstance(entity, UserEntity) and entity.created_at is None:
            entity.created_at = datetime.now(UTC)

    session.refresh = AsyncMock(side_effect=refresh)
    return session


def _override_db(session: MagicMock) -> Iterator[MagicMock]:
    app.dependency_overrides[get_db] = lambda: session
    yield session
    app.dependency_overrides.clear()


@pytest.fixture
def session() -> Iterator[MagicMock]:
    """Atrapa sesji, w której podany e-mail jest wolny."""
    yield from _override_db(_fake_session(email_taken=False))


@pytest.fixture
def session_email_taken() -> Iterator[MagicMock]:
    """Atrapa sesji, w której konto o podanym e-mailu już istnieje."""
    yield from _override_db(_fake_session(email_taken=True))
