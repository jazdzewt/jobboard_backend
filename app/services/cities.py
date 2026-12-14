"""Lista miast w Polsce (plik ``settings.cities_file``) i sprawdzanie, czy miasto na niej jest."""

import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import cache

from app.config import settings


@dataclass(frozen=True)
class City:
    """Miasto z listy: nazwa w oficjalnej pisowni, województwo i liczba ludności."""

    name: str
    voivodeship: str
    population: int


def _key(name: str) -> str:
    """Klucz porównania: bez wielkości liter i z pojedynczymi spacjami."""
    return " ".join(name.split()).casefold()


# Minimalne podobieństwo (0-1) dla dopasowań z literówką, np. "Krakuw" -> "Kraków".
_FUZZY_MIN_RATIO = 0.75


def _search_key(text: str) -> str:
    """Klucz wyszukiwania: jak ``_key``, ale bez polskich znaków (``"Łódź"`` -> ``"lodz"``)."""
    # "ł" nie rozkłada się w NFD na "l" + znak diakrytyczny, więc zamieniamy je ręcznie.
    text = _key(text).replace("ł", "l")
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char))


@cache
def list_cities() -> tuple[City, ...]:
    """Wszystkie miasta z pliku, w kolejności alfabetycznej; plik jest czytany raz."""
    cities = []
    for line in settings.cities_file.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        name, voivodeship, population = line.split(";")
        cities.append(City(name.strip(), voivodeship.strip(), int(population)))
    return tuple(cities)


@cache
def _names_by_key() -> dict[str, str]:
    return {_key(city.name): city.name for city in list_cities()}


def canonical_city_name(name: str) -> str:
    """Zwraca nazwę miasta w oficjalnej pisowni, np. ``"  bielsko-biała"`` -> ``"Bielsko-Biała"``.

    Raises:
        ValueError: gdy miasta nie ma na liście miast w Polsce.
    """
    canonical = _names_by_key().get(_key(name))
    if canonical is None:
        raise ValueError("Unknown city, expected a city in Poland")
    return canonical


@cache
def _search_index() -> tuple[tuple[City, str], ...]:
    return tuple((city, _search_key(city.name)) for city in list_cities())


def search_cities(query: str, limit: int) -> list[City]:
    """Miasta pasujące do wpisanego tekstu, od najlepiej pasujących (do podpowiedzi).

    Wielkość liter i polskie znaki nie mają znaczenia (``"lodz"`` znajdzie Łódź).
    Kolejność: najpierw nazwy zaczynające się od tekstu, potem te, w których od tekstu
    zaczyna się któreś słowo (``"wisl"`` -> Józefów nad Wisłą, ``"biala"`` -> Bielsko-Biała),
    potem zawierające tekst gdziekolwiek, a na końcu podobne (literówki, np. ``"krakuw"``).
    W grupach dokładnych dopasowań większe miasta są wyżej (``"b"`` -> Białystok,
    Bydgoszcz...), a wśród podobnych decyduje podobieństwo, potem wielkość miasta.
    """
    needle = _search_key(query)
    if not needle:
        return []

    ranked: list[tuple[int, float, City]] = []
    for city, key in _search_index():
        words = key.replace("-", " ").split()
        if key.startswith(needle):
            ranked.append((0, 0, city))
        elif any(word.startswith(needle) for word in words):
            ranked.append((1, 0, city))
        elif needle in key:
            ranked.append((2, 0, city))
        else:
            # Porównujemy z początkiem nazwy tej samej długości co wpisany tekst, żeby
            # niedokończone słowo z literówką ("krakuw" przy "Kraków") też pasowało.
            ratio = SequenceMatcher(None, needle, key[: len(needle)]).ratio()
            full_ratio = SequenceMatcher(None, needle, key).ratio()
            best = max(ratio, full_ratio)
            if len(needle) >= 3 and best >= _FUZZY_MIN_RATIO:
                ranked.append((3, -best, city))

    ranked.sort(key=lambda r: (r[0], r[1], -r[2].population))
    return [city for *_, city in ranked[:limit]]
