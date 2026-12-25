"""Wspólne fixture'y testów: atrapy bazy, Redisa, magazynu plików i modułu AI podpinane pod zależności."""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fakeredis import FakeAsyncRedis

from app.database import get_db
from app.dependencies import (
    get_ai_module_client,
    get_blacklist_validator,
    get_redis,
    get_storage,
)
from app.main import app
from app.models.domain import (
    CompanyEntity,
    JobOfferEntity,
    OutboxEntity,
    OutboxKind,
    UserEntity,
    UserRole,
)
from app.security import rate_limit
from app.security.tokens import create_access_token
from app.validators.blacklist_validator import BlacklistValidator

# Słowo z testowej blacklisty (fixture ``blacklist``).
BLACKLISTED_WORD = "zakazane"


@pytest_asyncio.fixture(autouse=True)
async def fake_redis() -> AsyncIterator[FakeAsyncRedis]:
    """Pusta atrapa Redisa dla każdego testu, więc limity nie przechodzą między testami."""
    redis = FakeAsyncRedis()
    # Zapasowe liczniki są w pamięci procesu, więc też trzeba je zerować.
    rate_limit._local_counters = rate_limit._LocalCounters()
    app.dependency_overrides[get_redis] = lambda: redis
    yield redis
    app.dependency_overrides.pop(get_redis, None)
    await redis.aclose()


@pytest.fixture(autouse=True)
def blacklist(tmp_path) -> Iterator[BlacklistValidator]:
    """Walidator z testową blacklistą zawierającą tylko ``BLACKLISTED_WORD``."""
    path = tmp_path / "blacklist.txt"
    path.write_text(f"{BLACKLISTED_WORD}\n", encoding="utf-8")
    validator = BlacklistValidator(path)
    app.dependency_overrides[get_blacklist_validator] = lambda: validator
    yield validator
    app.dependency_overrides.pop(get_blacklist_validator, None)


@pytest.fixture(autouse=True)
def fake_storage() -> Iterator[MagicMock]:
    """Atrapa magazynu plików, więc testy nie potrzebują SeaweedFS."""
    storage = MagicMock()
    storage.put = AsyncMock()
    storage.delete = AsyncMock()
    storage.delete_prefix = AsyncMock(return_value=0)
    app.dependency_overrides[get_storage] = lambda: storage
    yield storage
    app.dependency_overrides.pop(get_storage, None)


@pytest.fixture(autouse=True)
def fake_ai_module_client() -> Iterator[MagicMock]:
    """Atrapa klienta modułu AI, więc testy nie potrzebują działającego modułu AI."""
    ai_module_client = MagicMock()
    ai_module_client.get_constants = AsyncMock(
        return_value={
            "job_categories": ["Engineering & Architecture", "Marketing", "Other"],
            "max_job_categories": 3,
            "experience_levels": ["0", "0-2", "3-5", "5+"],
            "max_skills": 20,
            "max_skill_length": 20,
            "max_cv_word_limit": 800,
        }
    )
    ai_module_client.process_cv = AsyncMock(return_value={})
    ai_module_client.save_cv = AsyncMock(return_value={"status": "CV added to the queue!"})
    ai_module_client.get_cv_save_status = AsyncMock(return_value={"status": "saved"})
    ai_module_client.get_cv_attributes = AsyncMock(return_value={})
    ai_module_client.update_cv_attributes = AsyncMock(return_value={})
    ai_module_client.set_cv_active = AsyncMock()
    ai_module_client.set_cv_inactive = AsyncMock()
    ai_module_client.delete_cv = AsyncMock()
    ai_module_client.delete_all_cvs = AsyncMock()
    ai_module_client.process_offer = AsyncMock(return_value={})
    ai_module_client.save_offer = AsyncMock(return_value={"status": "Offer added to the queue!"})
    ai_module_client.search_offers = AsyncMock(return_value={"total": 0, "items": []})
    ai_module_client.set_offer_details = AsyncMock()
    ai_module_client.get_offer_save_status = AsyncMock(return_value={"status": "saved"})
    ai_module_client.get_offer_attributes = AsyncMock(return_value={})
    ai_module_client.update_offer_attributes = AsyncMock(return_value={})
    ai_module_client.set_offer_active = AsyncMock()
    ai_module_client.set_offer_inactive = AsyncMock()
    ai_module_client.get_health = AsyncMock(return_value={"database": "ok", "llm": "ok"})
    ai_module_client.get_cv_matches = AsyncMock(
        return_value={"pending": False, "total": 0, "matches": []}
    )
    ai_module_client.get_offer_matches = AsyncMock(
        return_value={"pending": False, "total": 0, "matches": []}
    )
    ai_module_client.score_cv = AsyncMock(return_value={})
    ai_module_client.set_offer_period = AsyncMock()
    ai_module_client.delete_offer = AsyncMock()
    ai_module_client.delete_all_offers = AsyncMock()
    app.dependency_overrides[get_ai_module_client] = lambda: ai_module_client
    yield ai_module_client
    app.dependency_overrides.pop(get_ai_module_client, None)


def _fake_session() -> MagicMock:
    """Sesja, która nic nie zapisuje; ``refresh`` uzupełnia pola nadawane przez bazę."""
    session = MagicMock()
    session.scalar = AsyncMock(return_value=False)
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    session.execute = AsyncMock()
    session.get = AsyncMock(return_value=None)

    async def refresh(entity: object) -> None:
        # Bez bazy te pola są po ``commit`` puste (w modelu są typowane jako niepuste).
        if isinstance(entity, (UserEntity, CompanyEntity, JobOfferEntity)):
            entity.id = entity.id or uuid4()
        if isinstance(entity, (UserEntity, JobOfferEntity)):
            entity.created_at = entity.created_at or datetime.now(UTC)

    session.refresh = AsyncMock(side_effect=refresh)
    return session


def _override_db(session: MagicMock) -> Iterator[MagicMock]:
    app.dependency_overrides[get_db] = lambda: session
    yield session
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def session() -> Iterator[MagicMock]:
    """Atrapa sesji, w której podany e-mail jest wolny."""
    yield from _override_db(_fake_session())


def queued(session: MagicMock) -> list[tuple[OutboxKind, UUID, UUID, bool]]:
    """Wpisy dodane do outboxa: rodzaj, rekord, właściciel i czy są opóźnione (strażnik)."""
    added = [call.args[0] for call in session.add.call_args_list]
    return [
        (entry.kind, entry.entity_id, entry.owner_id, entry.available_at > datetime.now(UTC))
        for entry in added
        if isinstance(entry, OutboxEntity)
    ]


def make_user(role: UserRole, password_hash: str, **overrides) -> UserEntity:
    """Użytkownik jak wczytany z bazy (z ``id`` i ``created_at``)."""
    fields = {
        "id": uuid4(),
        "email": "jan@example.com",
        "password_hash": password_hash,
        "role": role,
        "is_blocked": False,
        "token_version": 0,
        "email_verified_at": datetime.now(UTC),
        "created_at": datetime.now(UTC),
    }
    return UserEntity(**(fields | overrides))


def bearer(user: UserEntity) -> dict[str, str]:
    """Nagłówek ``Authorization`` z ważnym tokenem dla użytkownika."""
    return {"Authorization": f"Bearer {create_access_token(user.id, user.token_version)}"}
