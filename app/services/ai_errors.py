"""Zamiana błędów modułu AI na odpowiedzi HTTP, wspólna dla CV i ofert."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import HTTPException

from app.ai_module_client import AIServiceError, AIServiceResponseError

logger = logging.getLogger(__name__)


@contextmanager
def ai_errors(subject: str) -> Iterator[None]:
    """Zamienia błędy modułu AI na odpowiedzi HTTP.

    Odrzucenie przez moduł AI (4xx, np. 422 przy niedozwolonej treści) jest
    przekazywane użytkownikowi z tym samym kodem i komunikatem. Błąd serwera modułu AI
    daje 502, a brak połączenia 503.

    Args:
        subject: Czego dotyczy analiza (``"CV"``, ``"Offer"``), do komunikatów błędów.
    """
    unavailable = f"{subject} analysis service is unavailable, try again later!"
    try:
        yield
    except AIServiceResponseError as e:
        if 400 <= e.status_code < 500:
            raise HTTPException(e.status_code, e.detail)
        logger.error("AI service error %s: %s", e.status_code, e.detail)
        if e.status_code == 503:
            raise HTTPException(503, unavailable)
        raise HTTPException(
            502, e.detail if isinstance(e.detail, str) else f"{subject} analysis failed!"
        )
    except AIServiceError:
        logger.exception("AI service unavailable")
        raise HTTPException(503, unavailable)
