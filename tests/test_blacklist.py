"""Testy blacklisty słów (``BlacklistValidator``) i ``validate_text``."""

import pytest
from fastapi import HTTPException

from app.api.validation import validate_text
from app.validators.blacklist_validator import BlacklistValidator


@pytest.fixture
def validator(tmp_path) -> BlacklistValidator:
    path = tmp_path / "blacklist.txt"
    path.write_text("Zakazane\n\n  brzydkie słowo  \n", encoding="utf-8")
    return BlacklistValidator(path)


def test_empty_lines_are_skipped(validator) -> None:
    assert validator.template == {"zakazane", "brzydkie słowo"}


@pytest.mark.parametrize("phrase", ["zakazane", "ZAKAZANE", "  Zakazane ", "brzydkie słowo"])
def test_blacklisted_phrase_is_rejected(validator, phrase) -> None:
    assert validator.validate(phrase) is False


@pytest.mark.parametrize("phrase", ["dozwolone", "zakazanej", "brzydkie", ""])
def test_other_phrase_is_allowed(validator, phrase) -> None:
    # Porównywana jest cała fraza, więc odmiana albo fragment nie są blokowane.
    assert validator.validate(phrase) is True


def test_empty_blacklist_allows_everything(tmp_path) -> None:
    path = tmp_path / "blacklist.txt"
    path.write_text("", encoding="utf-8")

    assert BlacklistValidator(path).validate("cokolwiek") is True


def test_validate_text_accepts_clean_text(validator) -> None:
    validate_text("Jan Kowalski", validator)


@pytest.mark.parametrize("text", ["Firma Zakazane", "Firma (zakazane), sp. z o.o.", "ZAKAZANE!"])
def test_validate_text_rejects_blacklisted_word(validator, text) -> None:
    # Interpunkcja i wielkość liter przy słowie nie omijają blacklisty.
    with pytest.raises(HTTPException) as exc_info:
        validate_text(text, validator)

    assert exc_info.value.status_code == 422
    assert exc_info.value.detail == "Inappropriate content, word blacklisted!"
