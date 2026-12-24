"""Zamiana błędów modułu AI na odpowiedzi HTTP, wspólna dla CV i ofert."""

import logging
from collections.abc import Generator
from contextlib import contextmanager

from fastapi import HTTPException

from app.clients.ai_module import AIServiceError, AIServiceResponseError

logger = logging.getLogger(__name__)


@contextmanager
def ai_errors(subject: str, *, missing_is_pending: bool = False) -> Generator[None]:
    """Zamienia błędy modułu AI na odpowiedzi HTTP.

    Odrzucenie przez moduł AI (4xx, np. 422 przy niedozwolonej treści) jest
    przekazywane użytkownikowi z tym samym kodem i komunikatem. Błąd serwera modułu AI
    daje 502, a brak połączenia 503.

    Args:
        subject: Czego dotyczy analiza (``"CV"``, ``"Offer"``), do komunikatów błędów.
        missing_is_pending: Zamienia 404 z modułu AI na 409. Do operacji na rekordzie,
            który jest już w bazie backendu: moduł AI zapisuje CV i oferty w tle,
            więc tuż po ``/save`` może ich jeszcze nie mieć.
    """
    unavailable = f"{subject} analysis service is unavailable, try again later!"
    try:
        yield
    except AIServiceResponseError as e:
        if missing_is_pending and e.status_code == 404:
            raise HTTPException(409, f"{subject} is still being processed, try again in a moment!")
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
