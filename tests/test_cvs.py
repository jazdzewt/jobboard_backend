"""Testy dodawania CV (``/api/cvs/process`` i ``/save``) bez bazy, ClamAV, SeaweedFS i modułu AI."""

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fakeredis import FakeAsyncRedis
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError

from app.clients import antivirus
from app.clients.ai_module import AIServiceError, AIServiceResponseError
from app.clients.storage import StorageError
from app.main import app
from app.models.domain import CVFileEntity, OutboxKind, UserEntity, UserRole
from app.resources.constants import AI_MODULE_RATE_LIMIT, CV_DRAFT_TTL_SECONDS, MAX_CV_BYTES
from app.services.cvs import clean_filename
from tests.conftest import bearer, make_user, queued

client = TestClient(app)

URL = "/api/cvs"
PDF = b"%PDF-1.7\n" + b"\x00" * 64
SAVE_BODY = {"job_categories": ["Backend"], "skills": ["Python", "SQL"], "experience": "0-2"}


@pytest.fixture
def ai(fake_ai_module_client) -> MagicMock:
    """Atrapa modułu AI, która zwraca szkic atrybutów z CV."""
    fake_ai_module_client.process_cv.return_value = {
        "job_categories": ["Backend"],
        "skills": ["Python"],
        "experience": None,
    }
    return fake_ai_module_client


@pytest.fixture
def scan(monkeypatch) -> AsyncMock:
    """Atrapa skanowania ClamAV; domyślnie plik jest czysty."""
    mock = AsyncMock(return_value=antivirus.ScanResult(clean=True))
    monkeypatch.setattr(antivirus, "scan_bytes", mock)
    return mock


@pytest.fixture
def storage(fake_storage) -> MagicMock:
    return fake_storage


@pytest.fixture
def candidate(session) -> UserEntity:
    """Zalogowany kandydat; sesja uzupełnia ``created_at`` zapisanego CV."""
    user = make_user(UserRole.CANDIDATE, "hash")
    session.get = AsyncMock(return_value=user)
    session.add = MagicMock()
    session.flush = AsyncMock()

    async def refresh(entity: object) -> None:
        if isinstance(entity, CVFileEntity):
            entity.created_at = datetime.now(UTC)

    session.refresh = AsyncMock(side_effect=refresh)
    return user


def _process(user: UserEntity, data: bytes = PDF, filename: str = "cv_jan.pdf", consent="true"):
    return client.post(
        f"{URL}/process",
        files={"file": (filename, data, "application/pdf")},
        data={"consent": consent},
        headers=bearer(user),
    )


async def _put_draft(redis: FakeAsyncRedis, user: UserEntity, file_uuid: UUID) -> None:
    await redis.set(
        f"cv_upload:{file_uuid}",
        json.dumps(
            {
                "user_id": str(user.id),
                "filename": "cv_jan.pdf",
                "storage_path": f"cvs/{user.id}/{file_uuid}.pdf",
                "consent_at": "2026-12-12T10:00:00+00:00",
            }
        ),
    )


def _save(user: UserEntity, file_uuid: UUID, **overrides):
    return client.post(
        f"{URL}/save",
        json={"file_uuid": str(file_uuid)} | SAVE_BODY | overrides,
        headers=bearer(user),
    )


# --- /process ---


@pytest.mark.asyncio
async def test_process_scans_sends_to_ai_and_stores_draft(
    candidate, session, ai, scan, storage, fake_redis
) -> None:
    response = _process(candidate)

    assert response.status_code == 200
    body = response.json()
    file_uuid = UUID(body["file_uuid"])
    assert body == {
        "file_uuid": str(file_uuid),
        "filename": "cv_jan.pdf",
        "job_categories": ["Backend"],
        "skills": ["Python"],
        "experience": None,
    }
    scan.assert_awaited_once_with(PDF)
    ai.process_cv.assert_awaited_once_with(candidate.id, file_uuid, "cv_jan.pdf", PDF)
    storage_path = f"cvs/{candidate.id}/{file_uuid}.pdf"
    storage.put.assert_awaited_once_with(storage_path, PDF, "application/pdf")
    # Strażnik usunie plik, jeśli kandydat nie zatwierdzi szkicu.
    assert queued(session) == [(OutboxKind.CV_FILE, file_uuid, candidate.id, True)]

    draft = json.loads(await fake_redis.get(f"cv_upload:{file_uuid}"))
    assert draft["user_id"] == str(candidate.id)
    assert draft["storage_path"] == storage_path
    assert 0 < await fake_redis.ttl(f"cv_upload:{file_uuid}") <= CV_DRAFT_TTL_SECONDS


def test_process_without_consent_returns_422(candidate, ai, scan) -> None:
    response = _process(candidate, consent="false")

    assert response.status_code == 422
    scan.assert_not_awaited()
    ai.process_cv.assert_not_awaited()


def test_process_not_pdf_returns_415(candidate, ai, scan) -> None:
    # Rozszerzenie i typ od klienta wskazują PDF, ale liczy się zawartość.
    response = _process(candidate, data=b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

    assert response.status_code == 415
    scan.assert_not_awaited()
    ai.process_cv.assert_not_awaited()


def test_process_too_large_returns_413(candidate, ai, scan) -> None:
    response = _process(candidate, data=PDF + b"\x00" * MAX_CV_BYTES)

    assert response.status_code == 413
    scan.assert_not_awaited()


def test_process_empty_file_returns_422(candidate, ai, scan) -> None:
    assert _process(candidate, data=b"").status_code == 422
    scan.assert_not_awaited()


def test_process_infected_file_is_not_sent_to_ai(candidate, ai, scan, storage) -> None:
    scan.return_value = antivirus.ScanResult(clean=False, signature="Eicar-Test-Signature")

    response = _process(candidate)

    assert response.status_code == 422
    ai.process_cv.assert_not_awaited()
    storage.put.assert_not_awaited()


def test_process_rejected_by_ai_passes_error_and_stores_nothing(
    candidate, ai, scan, storage
) -> None:
    ai.process_cv.side_effect = AIServiceResponseError(
        422, "Inappropriate content, word blacklisted!"
    )

    response = _process(candidate)

    assert response.status_code == 422
    assert response.json() == {"detail": "Inappropriate content, word blacklisted!"}
    storage.put.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (AIServiceError("connection refused"), 503),
        (AIServiceResponseError(503, "LLM service unavailable"), 503),
        (AIServiceResponseError(500, "Could not extract text from PDF!"), 502),
    ],
)
def test_process_ai_failure(candidate, ai, scan, storage, error, status) -> None:
    ai.process_cv.side_effect = error

    assert _process(candidate).status_code == status
    storage.put.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_storage_down_returns_503(candidate, ai, scan, storage, fake_redis) -> None:
    storage.put.side_effect = StorageError("connection refused")

    response = _process(candidate)

    assert response.status_code == 503
    assert await fake_redis.keys("cv_upload:*") == []


def test_process_as_employer_returns_403(session, ai, scan) -> None:
    user = make_user(UserRole.EMPLOYER, "hash")
    session.get = AsyncMock(return_value=user)

    assert _process(user).status_code == 403
    scan.assert_not_awaited()


def test_process_without_token_returns_401(ai) -> None:
    response = client.post(
        f"{URL}/process", files={"file": ("cv.pdf", PDF)}, data={"consent": "true"}
    )

    assert response.status_code == 401


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("cv.pdf", "cv.pdf"),
        ("C:\\Users\\jan\\cv.pdf", "cv.pdf"),
        ("../../etc/cv.pdf", "cv.pdf"),
        ("", "cv.pdf"),
        (None, "cv.pdf"),
        ("a" * 300 + ".pdf", "a" * 255),
    ],
)
def test_clean_filename(raw, expected) -> None:
    assert clean_filename(raw) == expected


# --- /save ---


@pytest.mark.asyncio
async def test_save_confirms_in_ai_and_saves_active_cv(candidate, session, ai, fake_redis) -> None:
    file_uuid = uuid4()
    await _put_draft(fake_redis, candidate, file_uuid)

    response = _save(candidate, file_uuid)

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(file_uuid)
    assert body["filename"] == "cv_jan.pdf"
    assert body["is_active"] is True

    ai.save_cv.assert_awaited_once_with(
        candidate.id, file_uuid, ["Backend"], ["Python", "SQL"], "0-2"
    )
    cv = session.add.call_args.args[0]
    assert cv.candidate_id == candidate.id
    assert cv.storage_path == f"cvs/{candidate.id}/{file_uuid}.pdf"
    # Najpierw dezaktywacja poprzedniego aktywnego CV, potem zapis nowego.
    session.execute.assert_awaited_once()
    assert queued(session) == [(OutboxKind.CV, file_uuid, candidate.id, True)] * 2
    assert session.commit.await_count == 2  # strażnicy, potem CV
    assert await fake_redis.get(f"cv_upload:{file_uuid}") is None


def test_save_without_draft_returns_404(candidate, session, ai) -> None:
    response = _save(candidate, uuid4())

    assert response.status_code == 404
    ai.save_cv.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_save_draft_of_other_user_returns_404(candidate, session, ai, fake_redis) -> None:
    file_uuid = uuid4()
    await _put_draft(fake_redis, make_user(UserRole.CANDIDATE, "hash"), file_uuid)

    response = _save(candidate, file_uuid)

    assert response.status_code == 404
    ai.save_cv.assert_not_awaited()


@pytest.mark.asyncio
async def test_save_rejected_by_ai_rolls_back(candidate, session, ai, fake_redis) -> None:
    file_uuid = uuid4()
    await _put_draft(fake_redis, candidate, file_uuid)
    ai.save_cv.side_effect = AIServiceResponseError(422, "Wrong experience format!")

    response = _save(candidate, file_uuid, experience="10+")

    assert response.status_code == 422
    assert response.json() == {"detail": "Wrong experience format!"}
    session.rollback.assert_awaited_once()
    session.commit.assert_awaited_once()  # tylko strażnik
    # Szkic zostaje, więc kandydat może poprawić atrybuty i spróbować ponownie.
    assert await fake_redis.get(f"cv_upload:{file_uuid}") is not None


@pytest.mark.asyncio
async def test_save_when_ai_down_returns_503(candidate, session, ai, fake_redis) -> None:
    file_uuid = uuid4()
    await _put_draft(fake_redis, candidate, file_uuid)
    ai.save_cv.side_effect = AIServiceError("timeout")

    assert _save(candidate, file_uuid).status_code == 503
    session.rollback.assert_awaited_once()
    session.commit.assert_awaited_once()  # tylko strażnik


@pytest.mark.asyncio
async def test_save_already_saved_returns_409(candidate, session, ai, fake_redis) -> None:
    file_uuid = uuid4()
    await _put_draft(fake_redis, candidate, file_uuid)
    session.flush.side_effect = IntegrityError("INSERT", {}, Exception("duplicate key"))

    assert _save(candidate, file_uuid).status_code == 409
    ai.save_cv.assert_not_awaited()


@pytest.mark.asyncio
async def test_save_leaves_guard_when_commit_fails(candidate, session, ai, fake_redis) -> None:
    file_uuid = uuid4()
    await _put_draft(fake_redis, candidate, file_uuid)
    error = OperationalError("COMMIT", {}, Exception("connection lost"))
    committed_before_ai: list = []
    ai.save_cv.side_effect = lambda *_: committed_before_ai.extend(queued(session))
    session.commit.side_effect = [None, error]

    with pytest.raises(OperationalError):
        _save(candidate, file_uuid)

    # Strażnicy byli zatwierdzeni, zanim moduł AI dostał CV.
    assert committed_before_ai == [(OutboxKind.CV, file_uuid, candidate.id, True)] * 2


@pytest.mark.asyncio
async def test_save_already_accepted_by_ai_is_saved(candidate, session, ai, fake_redis) -> None:
    """Ponowienie po /save, które moduł AI przyjął, ale backend nie zapisał."""
    file_uuid = uuid4()
    await _put_draft(fake_redis, candidate, file_uuid)
    ai.save_cv.side_effect = AIServiceResponseError(409, "File already exists!")

    assert _save(candidate, file_uuid).status_code == 200
    assert session.commit.await_count == 2


@pytest.mark.asyncio
async def test_save_too_many_skills_returns_422(candidate, ai, fake_redis) -> None:
    file_uuid = uuid4()
    await _put_draft(fake_redis, candidate, file_uuid)

    response = _save(candidate, file_uuid, skills=[f"s{i}" for i in range(51)])

    assert response.status_code == 422
    ai.save_cv.assert_not_awaited()


def test_save_rate_limit(candidate, ai) -> None:
    for _ in range(AI_MODULE_RATE_LIMIT):
        assert _save(candidate, uuid4()).status_code == 404

    assert _save(candidate, uuid4()).status_code == 429
    ai.save_cv.assert_not_awaited()


# --- usuwanie ---


def _deleted(session: MagicMock, value) -> None:
    """Wynik ``DELETE ... RETURNING``: ``value`` albo ``None``, gdy nic nie usunięto."""
    result = MagicMock()
    result.scalar_one_or_none.return_value = value
    session.execute = AsyncMock(return_value=result)


def _delete_cv(user: UserEntity, cv_id: UUID):
    return client.delete(f"{URL}/delete/{cv_id}", headers=bearer(user))


def test_delete_cv_queues_ai_and_storage_cleanup(candidate, session, ai, storage) -> None:
    cv_id = uuid4()
    _deleted(session, cv_id)

    response = _delete_cv(candidate, cv_id)

    assert response.status_code == 200
    statement = session.execute.call_args.args[0]
    assert str(statement).startswith("DELETE FROM cv_files")
    assert queued(session) == [
        (OutboxKind.CV, cv_id, candidate.id, False),
        (OutboxKind.CV_FILE, cv_id, candidate.id, False),
    ]
    session.commit.assert_awaited_once()
    # Robi to outbox, więc CV da się usunąć także bez modułu AI i magazynu.
    ai.delete_cv.assert_not_awaited()
    storage.delete.assert_not_awaited()


def test_delete_cv_not_found_returns_404(candidate, session) -> None:
    _deleted(session, None)

    assert _delete_cv(candidate, uuid4()).status_code == 404
    session.commit.assert_not_awaited()
    assert queued(session) == []


def test_delete_cv_attached_to_application_returns_409(candidate, session) -> None:
    session.execute = AsyncMock(side_effect=IntegrityError("DELETE", {}, Exception("fk")))

    assert _delete_cv(candidate, uuid4()).status_code == 409
    session.rollback.assert_awaited_once()
    assert queued(session) == []


def test_delete_cv_as_employer_returns_403(session) -> None:
    user = make_user(UserRole.EMPLOYER, "hash")
    session.get = AsyncMock(return_value=user)

    assert _delete_cv(user, uuid4()).status_code == 403
    assert queued(session) == []


# --- atrybuty ---

AI_ATTRIBUTES = {
    "user_uuid": "ignored",
    "file_uuid": "ignored",
    "filename": "cv.pdf",
    "job_categories": ["Backend"],
    "skills": ["Python", "SQL"],
    "experience": "3-5",
}


def _own_cv(session: MagicMock, user: UserEntity) -> CVFileEntity:
    cv = CVFileEntity(
        id=uuid4(),
        candidate_id=user.id,
        filename="cv_jan.pdf",
        storage_path="x",
        is_active=True,
        consent_at=datetime.now(UTC),
    )
    session.scalar = AsyncMock(return_value=cv)
    return cv


def test_get_cv_attributes_returns_ai_attributes(candidate, session, ai) -> None:
    cv = _own_cv(session, candidate)
    ai.get_cv_attributes.return_value = AI_ATTRIBUTES

    response = client.get(f"{URL}/attributes/{cv.id}", headers=bearer(candidate))

    assert response.status_code == 200
    assert response.json() == {
        "id": str(cv.id),
        "filename": "cv_jan.pdf",
        "job_categories": ["Backend"],
        "skills": ["Python", "SQL"],
        "experience": "3-5",
    }
    ai.get_cv_attributes.assert_awaited_once_with(candidate.id, cv.id)


def test_get_attributes_of_unknown_cv_returns_404(candidate, session, ai) -> None:
    session.scalar = AsyncMock(return_value=None)

    response = client.get(f"{URL}/attributes/{uuid4()}", headers=bearer(candidate))

    assert response.status_code == 404
    ai.get_cv_attributes.assert_not_awaited()


def test_get_attributes_of_cv_not_yet_in_ai_returns_409(candidate, session, ai) -> None:
    cv = _own_cv(session, candidate)
    ai.get_cv_attributes.side_effect = AIServiceResponseError(404, "File not found!")

    response = client.get(f"{URL}/attributes/{cv.id}", headers=bearer(candidate))

    assert response.status_code == 409


def test_update_cv_attributes_sends_only_changed_fields(candidate, session, ai) -> None:
    cv = _own_cv(session, candidate)
    ai.update_cv_attributes.return_value = AI_ATTRIBUTES | {"skills": ["Go"]}

    response = client.patch(
        f"{URL}/attributes/{cv.id}", json={"skills": ["Go"]}, headers=bearer(candidate)
    )

    assert response.status_code == 200
    assert response.json()["skills"] == ["Go"]
    ai.update_cv_attributes.assert_awaited_once_with(candidate.id, cv.id, {"skills": ["Go"]})


def test_update_cv_attributes_empty_body_only_reads(candidate, session, ai) -> None:
    cv = _own_cv(session, candidate)
    ai.get_cv_attributes.return_value = AI_ATTRIBUTES

    response = client.patch(f"{URL}/attributes/{cv.id}", json={}, headers=bearer(candidate))

    assert response.status_code == 200
    ai.update_cv_attributes.assert_not_awaited()


@pytest.mark.parametrize("field", ["job_categories", "skills", "experience"])
def test_update_cv_attributes_rejects_null(candidate, session, ai, field) -> None:
    cv = _own_cv(session, candidate)

    response = client.patch(
        f"{URL}/attributes/{cv.id}", json={field: None}, headers=bearer(candidate)
    )

    assert response.status_code == 422
    ai.update_cv_attributes.assert_not_awaited()


def test_update_cv_attributes_rejected_by_ai_passes_error(candidate, session, ai) -> None:
    cv = _own_cv(session, candidate)
    ai.update_cv_attributes.side_effect = AIServiceResponseError(422, "Wrong experience format!")

    response = client.patch(
        f"{URL}/attributes/{cv.id}", json={"experience": "10+"}, headers=bearer(candidate)
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "Wrong experience format!"}


def test_update_cv_attributes_as_employer_returns_403(session, ai) -> None:
    user = make_user(UserRole.EMPLOYER, "hash")
    session.get = AsyncMock(return_value=user)

    response = client.patch(f"{URL}/attributes/{uuid4()}", json={}, headers=bearer(user))

    assert response.status_code == 403


# --- stan zapisu ---


@pytest.mark.parametrize("status", ["queued", "processing", "saved", "failed"])
def test_cv_save_status(candidate, session, ai, status) -> None:
    cv = _own_cv(session, candidate)
    ai.get_cv_save_status.return_value = {"file_uuid": str(cv.id), "status": status}

    response = client.get(f"{URL}/save-status/{cv.id}", headers=bearer(candidate))

    assert response.status_code == 200
    assert response.json() == {"id": str(cv.id), "save_status": status}
    ai.get_cv_save_status.assert_called_once_with(cv.id)


def test_save_status_of_cv_lost_by_ai_is_failed(candidate, session, ai) -> None:
    cv = _own_cv(session, candidate)
    ai.get_cv_save_status.side_effect = AIServiceResponseError(404, "Save job not found!")

    response = client.get(f"{URL}/save-status/{cv.id}", headers=bearer(candidate))

    assert response.status_code == 200
    assert response.json()["save_status"] == "failed"


def test_save_status_when_ai_is_down_returns_503(candidate, session, ai) -> None:
    cv = _own_cv(session, candidate)
    ai.get_cv_save_status.side_effect = AIServiceError("down")

    response = client.get(f"{URL}/save-status/{cv.id}", headers=bearer(candidate))

    assert response.status_code == 503


def test_save_status_of_unknown_cv_returns_404(candidate, session, ai) -> None:
    session.scalar = AsyncMock(return_value=None)

    response = client.get(f"{URL}/save-status/{uuid4()}", headers=bearer(candidate))

    assert response.status_code == 404
    ai.get_cv_save_status.assert_not_called()


# --- lista własnych CV ---


def _cv(user: UserEntity, *, is_active: bool) -> CVFileEntity:
    return CVFileEntity(
        id=uuid4(),
        candidate_id=user.id,
        filename="cv_jan.pdf",
        storage_path=f"cvs/{user.id}/{uuid4()}.pdf",
        is_active=is_active,
        consent_at=datetime.now(UTC),
        created_at=datetime.now(UTC),
    )


def _with_cvs(session: MagicMock, total: int, cvs: list[CVFileEntity]) -> None:
    session.scalar = AsyncMock(return_value=total)
    result = MagicMock()
    result.all.return_value = cvs
    session.scalars = AsyncMock(return_value=result)


def test_list_cvs_returns_own_cvs_active_first(candidate, session) -> None:
    active, older = _cv(candidate, is_active=True), _cv(candidate, is_active=False)
    _with_cvs(session, 2, [active, older])

    response = client.get(URL, params={"limit": 5, "offset": 0}, headers=bearer(candidate))

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert [(item["id"], item["is_active"]) for item in body["items"]] == [
        (str(active.id), True),
        (str(older.id), False),
    ]
    assert "storage_path" not in body["items"][0]

    statement = session.scalars.await_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "cv_files.candidate_id" in sql
    assert sql.split("ORDER BY ")[1].startswith("cv_files.is_active DESC, cv_files.created_at DESC")
    assert candidate.id in statement.compile(dialect=postgresql.dialect()).params.values()
    assert statement._limit == 5


def test_list_cvs_without_cvs_returns_empty_page(candidate, session) -> None:
    _with_cvs(session, 0, [])

    response = client.get(URL, headers=bearer(candidate))

    assert response.status_code == 200
    assert response.json() == {"total": 0, "items": []}


def test_list_cvs_as_employer_returns_403(session) -> None:
    user = make_user(UserRole.EMPLOYER, "hash")
    session.get = AsyncMock(return_value=user)

    assert client.get(URL, headers=bearer(user)).status_code == 403
