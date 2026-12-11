"""Testy zakładania konta pracodawcy (``/api/employer/accounts``) bez prawdziwej bazy danych."""

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

EMPLOYER = {
    "email": "hr@firma.pl",
    "password": "tajnehaslo123",
    "company_name": "Firma sp. z o.o.",
    "contact_email": "Kontakt@Firma.pl",
    "nip": "526-000-12-46",
}


def test_register_employer_creates_account_and_company(session) -> None:
    response = client.post("/api/employer/accounts/register", json=EMPLOYER)

    assert response.status_code == 200
    assert response.json()["role"] == "employer"

    user, company = session.add_all.call_args.args[0]
    assert company.owner is user
    assert company.name == "Firma sp. z o.o."
    assert company.contact_email == "kontakt@firma.pl"
    assert company.nip == "5260001246"


def test_register_employer_without_nip(session) -> None:
    payload = {key: value for key, value in EMPLOYER.items() if key != "nip"}

    response = client.post("/api/employer/accounts/register", json=payload)

    assert response.status_code == 200
    _, company = session.add_all.call_args.args[0]
    assert company.nip is None


@pytest.mark.parametrize("nip", ["5260001245", "123", "52600012AB"])
def test_register_employer_invalid_nip_returns_422(session, nip) -> None:
    response = client.post("/api/employer/accounts/register", json={**EMPLOYER, "nip": nip})

    assert response.status_code == 422


@pytest.mark.parametrize("missing", ["contact_email", "company_name"])
def test_register_employer_missing_required_field_returns_422(session, missing) -> None:
    payload = {key: value for key, value in EMPLOYER.items() if key != missing}

    response = client.post("/api/employer/accounts/register", json=payload)

    assert response.status_code == 422
