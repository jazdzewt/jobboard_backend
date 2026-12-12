"""Walidacja danych wejściowych endpointów; błędy zgłaszane jako HTTP 422."""

import string

from fastapi import HTTPException

from app.validators.base import InputValidator

_ERROR_STATUS_CODE = 422


def validate_text(text: str, blacklist_validator: InputValidator) -> None:
    """Sprawdza tekst słowo po słowie z blacklistą.

    Interpunkcja na brzegach słowa jest pomijana, żeby np. ``(słowo),`` nie omijało listy.

    Raises:
        HTTPException: 422, gdy tekst zawiera słowo z blacklisty.
    """
    for word in text.split():
        word = word.strip(string.punctuation)
        if word and not blacklist_validator.validate(word):
            raise HTTPException(_ERROR_STATUS_CODE, "Inappropriate content, word blacklisted!")
