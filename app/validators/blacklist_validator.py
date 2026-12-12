"""Walidacja fraz z listą zakazanych słów."""

from pathlib import Path

from app.validators.base import InputValidator


def _normalize_text(text: str) -> str:
    """Normalizuje tekst do porównań: usuwa białe znaki z brzegów i zmienia na małe litery."""
    return text.strip().lower()


def _load_blacklist_file(path: Path) -> set[str]:
    """Wczytuje blacklistę (jedna fraza w linii), pomijając puste linie."""
    with open(path, encoding="utf-8") as f:
        return {_normalize_text(line) for line in f if line.strip()}


class BlacklistValidator(InputValidator):
    """Odrzuca frazy, które w całości znajdują się na blackliście.

    Porównanie ignoruje wielkość liter i białe znaki na brzegach.
    """

    def __init__(self, blacklist_file: Path):
        self.blacklist = blacklist_file

        self.template = _load_blacklist_file(self.blacklist)

    def validate(self, phrase: str) -> bool:
        """Zwraca ``True``, gdy fraza nie jest na blackliście."""
        return _normalize_text(phrase) not in self.template
