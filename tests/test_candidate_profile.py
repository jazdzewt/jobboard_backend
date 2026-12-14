"""Testy profilu kandydata (``/api/accounts/profile``) i listy miast, bez bazy."""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.domain import CandidateProfileEntity, UserEntity, UserRole
from app.resources.constants import CITY_SEARCH_MAX_LENGTH, CITY_SEARCH_MAX_LIMIT
from app.services.cities import canonical_city_name, list_cities, search_cities
from tests.conftest import BLACKLISTED_WORD, bearer, make_user

client = TestClient(app)

URL = "/api/accounts/profile"


@pytest.fixture
def candidate(session) -> tuple[UserEntity, CandidateProfileEntity]:
    """Zalogowany kandydat i jego profil zwracany przez atrapę sesji."""
    user = make_user(UserRole.CANDIDATE, "hash")
    profile = CandidateProfileEntity(
        user_id=user.id, first_name="Jan", last_name="Kowalski", phone=None, preferred_city=None
    )
    session.get = AsyncMock(return_value=user)
    session.scalar = AsyncMock(return_value=profile)
    return user, profile


# --- lista miast ---


def test_city_list_is_complete() -> None:
    cities = list_cities()

    assert len(cities) == 1026
    assert len({city.voivodeship for city in cities}) == 16


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("Warszawa", "Warszawa"),
        ("  kraków ", "Kraków"),
        ("BIELSKO-BIAŁA", "Bielsko-Biała"),
        ("józefów   nad  wisłą", "Józefów nad Wisłą"),
    ],
)
def test_canonical_city_name(given, expected) -> None:
    assert canonical_city_name(given) == expected


@pytest.mark.parametrize("name", ["Krakow", "Berlin", "Warszawa Centrum"])
def test_canonical_city_name_rejects_unknown(name) -> None:
    with pytest.raises(ValueError):
        canonical_city_name(name)


def test_get_cities_endpoint() -> None:
    response = client.get("/api/constants/cities")

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1026
    assert {"name": "Gdańsk", "voivodeship": "pomorskie"} in body


def _names(query: str, limit: int = 10) -> list[str]:
    return [city.name for city in search_cities(query, limit)]


def test_search_prefix_bigger_cities_first() -> None:
    assert _names("b", 3) == ["Bydgoszcz", "Białystok", "Bielsko-Biała"]


@pytest.mark.parametrize(
    ("query", "first"), [("lodz", "Łódź"), ("KRAK", "Kraków"), ("gda", "Gdańsk")]
)
def test_search_ignores_case_and_polish_letters(query, first) -> None:
    assert _names(query)[0] == first


def test_search_matches_later_words() -> None:
    names = _names("biala", 50)

    assert "Bielsko-Biała" in names
    assert "Józefów nad Wisłą" in _names("wisl", 50)


@pytest.mark.parametrize(("query", "expected"), [("krakuw", "Kraków"), ("warszwa", "Warszawa")])
def test_search_tolerates_typos(query, expected) -> None:
    assert _names(query)[0] == expected


@pytest.mark.parametrize("query", ["", "   ", "xyz"])
def test_search_without_matches_returns_empty(query) -> None:
    assert search_cities(query, 10) == []


def test_get_cities_with_query_returns_suggestions() -> None:
    response = client.get("/api/constants/cities", params={"q": "wro", "limit": 2})

    assert response.status_code == 200
    assert response.json() == [
        {"name": "Wrocław", "voivodeship": "dolnośląskie"},
        {"name": "Wronki", "voivodeship": "wielkopolskie"},
    ]


@pytest.mark.parametrize("limit", [0, CITY_SEARCH_MAX_LIMIT + 1])
def test_get_cities_invalid_limit_returns_422(limit) -> None:
    response = client.get("/api/constants/cities", params={"q": "wro", "limit": limit})

    assert response.status_code == 422


def test_city_search_max_length_fits_longest_city() -> None:
    assert max(len(city.name) for city in list_cities()) <= CITY_SEARCH_MAX_LENGTH


def test_get_cities_too_long_query_returns_422() -> None:
    response = client.get("/api/constants/cities", params={"q": "a" * (CITY_SEARCH_MAX_LENGTH + 1)})

    assert response.status_code == 422


# --- odczyt profilu ---


def test_get_profile_returns_profile(candidate) -> None:
    user, _ = candidate

    response = client.get(URL, headers=bearer(user))

    assert response.status_code == 200
    assert response.json() == {
        "first_name": "Jan",
        "last_name": "Kowalski",
        "phone": None,
        "preferred_city": None,
    }


def test_get_profile_as_employer_returns_403(session) -> None:
    user = make_user(UserRole.EMPLOYER, "hash")
    session.get = AsyncMock(return_value=user)

    assert client.get(URL, headers=bearer(user)).status_code == 403


def test_get_profile_without_token_returns_401() -> None:
    assert client.get(URL).status_code == 401


def test_get_profile_missing_returns_404(candidate, session) -> None:
    user, _ = candidate
    session.scalar = AsyncMock(return_value=None)

    assert client.get(URL, headers=bearer(user)).status_code == 404


# --- zmiana profilu ---


def test_patch_updates_only_given_fields(candidate, session) -> None:
    user, profile = candidate

    response = client.patch(
        URL, json={"first_name": " Anna ", "preferred_city": "wrocław"}, headers=bearer(user)
    )

    assert response.status_code == 200
    assert response.json()["preferred_city"] == "Wrocław"
    assert profile.first_name == "Anna"
    assert profile.last_name == "Kowalski"
    assert profile.preferred_city == "Wrocław"
    session.commit.assert_awaited_once()


def test_patch_null_clears_city(candidate) -> None:
    user, profile = candidate
    profile.preferred_city = "Kraków"

    response = client.patch(URL, json={"preferred_city": None}, headers=bearer(user))

    assert response.status_code == 200
    assert profile.preferred_city is None


def test_patch_unknown_city_returns_422(candidate, session) -> None:
    user, profile = candidate

    response = client.patch(URL, json={"preferred_city": "Berlin"}, headers=bearer(user))

    assert response.status_code == 422
    assert profile.preferred_city is None
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("field", ["first_name", "last_name"])
def test_patch_null_name_returns_422(candidate, session, field) -> None:
    user, _ = candidate

    response = client.patch(URL, json={field: None}, headers=bearer(user))

    assert response.status_code == 422
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("field", ["first_name", "last_name"])
def test_patch_blacklisted_name_returns_422(candidate, session, field) -> None:
    user, profile = candidate

    response = client.patch(URL, json={field: BLACKLISTED_WORD}, headers=bearer(user))

    assert response.status_code == 422
    assert response.json() == {"detail": "Inappropriate content, word blacklisted!"}
    assert profile.first_name == "Jan"
    session.commit.assert_not_awaited()


def test_patch_ignores_phone(candidate) -> None:
    user, profile = candidate

    response = client.patch(URL, json={"phone": "+48123456789"}, headers=bearer(user))

    assert response.status_code == 200
    assert profile.phone is None
