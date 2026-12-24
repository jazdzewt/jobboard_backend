"""Testy profilu firmy pracodawcy (``/api/employer/accounts/company``) bez bazy i ClamAV."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.clients import antivirus
from app.main import app
from app.models.domain import CompanyApprovalStatus, CompanyEntity, UserEntity, UserRole
from app.resources.constants import (
    COMPANY_DESCRIPTION_MAX_LENGTH,
    MAX_LOGO_BYTES,
    UPLOAD_RATE_LIMIT,
)
from tests.conftest import BLACKLISTED_WORD, bearer, make_user

client = TestClient(app)

URL = "/api/employer/accounts/company"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 64


def _company(owner: UserEntity, **overrides) -> CompanyEntity:
    fields = {
        "id": uuid4(),
        "owner_user_id": owner.id,
        "name": "Firma",
        "contact_email": "kontakt@firma.pl",
        "description": None,
        "nip": None,
        "logo": None,
        "logo_content_type": None,
        "approval_status": CompanyApprovalStatus.PENDING,
    }
    return CompanyEntity(**(fields | overrides))


@pytest.fixture
def employer(session) -> tuple[UserEntity, CompanyEntity]:
    """Zalogowany pracodawca i jego firma zwracana przez atrapę sesji."""
    user = make_user(UserRole.EMPLOYER, "hash")
    company = _company(user)
    session.get = AsyncMock(return_value=user)
    session.scalar = AsyncMock(return_value=company)
    return user, company


@pytest.fixture
def scan(monkeypatch) -> AsyncMock:
    """Atrapa skanowania ClamAV; domyślnie plik jest czysty."""
    mock = AsyncMock(return_value=antivirus.ScanResult(clean=True))
    monkeypatch.setattr(antivirus, "scan_bytes", mock)
    return mock


def _upload(user: UserEntity, data: bytes, content_type: str = "image/png"):
    return client.put(
        f"{URL}/logo", files={"file": ("logo", data, content_type)}, headers=bearer(user)
    )


# --- odczyt profilu ---


def test_get_company_returns_profile(employer) -> None:
    user, company = employer

    response = client.get(URL, headers=bearer(user))

    assert response.status_code == 200
    assert response.json() == {
        "id": str(company.id),
        "name": "Firma",
        "contact_email": "kontakt@firma.pl",
        "description": None,
        "nip": None,
        "has_logo": False,
        "approval_status": "pending",
        "rejection_reason": None,
    }


def test_get_company_as_candidate_returns_403(session) -> None:
    user = make_user(UserRole.CANDIDATE, "hash")
    session.get = AsyncMock(return_value=user)

    response = client.get(URL, headers=bearer(user))

    assert response.status_code == 403


def test_get_company_without_token_returns_401() -> None:
    assert client.get(URL).status_code == 401


def test_get_company_missing_returns_404(employer, session) -> None:
    user, _ = employer
    session.scalar = AsyncMock(return_value=None)

    response = client.get(URL, headers=bearer(user))

    assert response.status_code == 404


# --- zmiana profilu ---


def test_patch_updates_only_given_fields(employer, session) -> None:
    user, company = employer

    response = client.patch(
        URL,
        json={"description": " Robimy dobre oprogramowanie. "},
        headers=bearer(user),
    )

    assert response.status_code == 200
    assert company.description == "Robimy dobre oprogramowanie."
    assert company.name == "Firma"
    session.commit.assert_awaited_once()


def test_patch_null_clears_optional_field(employer) -> None:
    user, company = employer
    company.description = "Opis"

    response = client.patch(URL, json={"description": None}, headers=bearer(user))

    assert response.status_code == 200
    assert company.description is None


def test_patch_ignores_city(employer) -> None:
    user, company = employer

    response = client.patch(URL, json={"city": "Kraków"}, headers=bearer(user))

    assert response.status_code == 200
    assert "city" not in response.json()
    assert not hasattr(company, "city")


@pytest.mark.parametrize("field", ["name", "contact_email"])
def test_patch_null_required_field_returns_422(employer, session, field) -> None:
    user, _ = employer

    response = client.patch(URL, json={field: None}, headers=bearer(user))

    assert response.status_code == 422
    session.commit.assert_not_awaited()


def test_patch_nip_before_approval(employer) -> None:
    user, company = employer

    response = client.patch(URL, json={"nip": "123-456-32-18"}, headers=bearer(user))

    assert response.status_code == 200
    assert company.nip == "1234563218"
    assert company.approval_status == CompanyApprovalStatus.PENDING


@pytest.mark.parametrize("changes", [{"name": "Cudza firma"}, {"nip": "1234563218"}])
def test_patch_name_and_nip_are_frozen_after_approval(employer, session, changes) -> None:
    """Inaczej zatwierdzona firma mogłaby zmienić nazwę na cudzą."""
    user, company = employer
    company.approval_status = CompanyApprovalStatus.APPROVED

    response = client.patch(URL, json=changes, headers=bearer(user))

    assert response.status_code == 409
    assert (company.name, company.nip) == ("Firma", None)
    session.commit.assert_not_awaited()


def test_patch_of_approved_company_allows_other_fields_and_same_name(employer) -> None:
    user, company = employer
    company.approval_status = CompanyApprovalStatus.APPROVED

    response = client.patch(
        URL, json={"name": "Firma", "description": "Nowy opis"}, headers=bearer(user)
    )

    assert response.status_code == 200
    assert company.description == "Nowy opis"
    assert company.approval_status == CompanyApprovalStatus.APPROVED


def test_patch_resubmits_rejected_company(employer) -> None:
    user, company = employer
    company.approval_status = CompanyApprovalStatus.REJECTED
    company.rejection_reason = "Zły NIP"

    response = client.patch(URL, json={"nip": "1234563218"}, headers=bearer(user))

    assert response.json()["approval_status"] == "pending"
    assert response.json()["rejection_reason"] is None


@pytest.mark.parametrize("field", ["name", "description"])
def test_patch_blacklisted_word_returns_422(employer, session, field) -> None:
    user, company = employer

    response = client.patch(
        URL, json={field: f"Tekst ze słowem {BLACKLISTED_WORD}."}, headers=bearer(user)
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "Inappropriate content, word blacklisted!"}
    assert company.description is None
    session.commit.assert_not_awaited()


def test_patch_too_long_description_returns_422(employer) -> None:
    user, _ = employer

    response = client.patch(
        URL, json={"description": "a" * (COMPANY_DESCRIPTION_MAX_LENGTH + 1)}, headers=bearer(user)
    )

    assert response.status_code == 422


# --- logo ---


@pytest.mark.parametrize(
    ("data", "expected_type"),
    [(PNG, "image/png"), (JPEG, "image/jpeg"), (WEBP, "image/webp")],
)
def test_upload_logo_saves_scanned_image(employer, session, scan, data, expected_type) -> None:
    user, company = employer

    # Typ od klienta jest celowo zły: liczy się zawartość pliku.
    response = _upload(user, data, content_type="text/plain")

    assert response.status_code == 200
    assert response.json()["has_logo"] is True
    assert company.logo == data
    assert company.logo_content_type == expected_type
    scan.assert_awaited_once_with(data)
    session.commit.assert_awaited_once()


@pytest.mark.parametrize(
    "data", [b"GIF89a" + b"\x00" * 16, b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"%PDF-1.7"]
)
def test_upload_unsupported_type_returns_415(employer, session, scan, data) -> None:
    user, _ = employer

    response = _upload(user, data, content_type="image/png")

    assert response.status_code == 415
    scan.assert_not_awaited()
    session.commit.assert_not_awaited()


def test_upload_too_large_returns_413(employer, session, scan) -> None:
    user, _ = employer

    response = _upload(user, PNG + b"\x00" * MAX_LOGO_BYTES)

    assert response.status_code == 413
    scan.assert_not_awaited()
    session.commit.assert_not_awaited()


def test_upload_empty_file_returns_422(employer, scan) -> None:
    user, _ = employer

    response = _upload(user, b"")

    assert response.status_code == 422
    scan.assert_not_awaited()


def test_upload_infected_file_returns_422(employer, session, scan) -> None:
    user, company = employer
    scan.return_value = antivirus.ScanResult(clean=False, signature="Eicar-Test-Signature")

    response = _upload(user, PNG)

    assert response.status_code == 422
    assert response.json() == {"detail": "File rejected by antivirus!"}
    assert company.logo is None
    session.commit.assert_not_awaited()


def test_upload_when_antivirus_down_returns_503(employer, session, scan) -> None:
    user, company = employer
    scan.side_effect = antivirus.ClamAVError("connection refused")

    response = _upload(user, PNG)

    assert response.status_code == 503
    assert company.logo is None
    session.commit.assert_not_awaited()


def test_upload_rate_limit(employer, scan) -> None:
    user, _ = employer

    for _ in range(UPLOAD_RATE_LIMIT):
        assert _upload(user, PNG).status_code == 200

    response = _upload(user, PNG)

    assert response.status_code == 429


def test_get_logo_returns_image(employer) -> None:
    user, company = employer
    company.logo = PNG
    company.logo_content_type = "image/png"

    response = client.get(f"{URL}/logo", headers=bearer(user))

    assert response.status_code == 200
    assert response.content == PNG
    assert response.headers["content-type"] == "image/png"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_get_logo_missing_returns_404(employer) -> None:
    user, _ = employer

    response = client.get(f"{URL}/logo", headers=bearer(user))

    assert response.status_code == 404


def test_delete_logo_clears_it(employer, session) -> None:
    user, company = employer
    company.logo = PNG
    company.logo_content_type = "image/png"

    response = client.delete(f"{URL}/logo", headers=bearer(user))

    assert response.status_code == 200
    assert response.json()["has_logo"] is False
    assert company.logo is None
    assert company.logo_content_type is None
    session.commit.assert_awaited_once()
