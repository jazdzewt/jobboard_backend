"""Walidacja danych wejściowych endpointów: tekst (blacklista) i wgrywane pliki (typ, antywirus).

Błędy są zgłaszane jako ``HTTPException`` (głównie 422).
"""

import logging
import string

from fastapi import HTTPException, UploadFile

from app.clients import antivirus
from app.resources.constants import MAX_CV_BYTES, MAX_LOGO_BYTES
from app.validators.base import InputValidator

logger = logging.getLogger(__name__)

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


def detect_image_type(data: bytes) -> str | None:
    """Rozpoznaje PNG, JPEG i WebP po pierwszych bajtach pliku (sygnaturze).

    Typ podany przez klienta (``Content-Type``) można dowolnie podrobić, więc
    o typie decyduje zawartość pliku.

    Returns:
        Typ MIME z ``ALLOWED_LOGO_CONTENT_TYPES`` albo ``None`` dla innych plików.
    """
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


async def read_logo(file: UploadFile) -> tuple[bytes, str]:
    """Wczytuje wgrane logo i sprawdza jego rozmiar oraz typ.

    Returns:
        ``(dane, typ_MIME)``; typ jest rozpoznany z zawartości pliku.

    Raises:
        HTTPException: 413, gdy plik jest większy niż ``MAX_LOGO_BYTES``,
            415, gdy to nie PNG, JPEG ani WebP, 422, gdy plik jest pusty.
    """
    # Wczytujemy o bajt więcej niż limit, żeby wykryć za duży plik bez czytania całości.
    data = await file.read(MAX_LOGO_BYTES + 1)
    if not data:
        raise HTTPException(_ERROR_STATUS_CODE, "File is empty!")
    if len(data) > MAX_LOGO_BYTES:
        raise HTTPException(413, f"File is too large, max {MAX_LOGO_BYTES // 1024} KB!")

    content_type = detect_image_type(data)
    if content_type is None:
        raise HTTPException(415, "Unsupported file type, allowed: PNG, JPEG, WebP!")
    return data, content_type


async def read_cv_pdf(file: UploadFile) -> bytes:
    """Wczytuje wgrane CV i sprawdza, że to niepusty PDF w limicie rozmiaru.

    Typ jest rozpoznawany po sygnaturze ``%PDF-`` na początku pliku, a nie po
    rozszerzeniu ani ``Content-Type`` od klienta.

    Raises:
        HTTPException: 413, gdy plik jest większy niż ``MAX_CV_BYTES``,
            415, gdy to nie PDF, 422, gdy plik jest pusty.
    """
    data = await file.read(MAX_CV_BYTES + 1)
    if not data:
        raise HTTPException(_ERROR_STATUS_CODE, "File is empty!")
    if len(data) > MAX_CV_BYTES:
        raise HTTPException(413, f"File is too large, max {MAX_CV_BYTES // (1024 * 1024)} MB!")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(415, "Unsupported file type, only PDF is allowed!")
    return data


async def ensure_no_virus(data: bytes) -> None:
    """Skanuje plik antywirusem ClamAV.

    Gdy antywirus nie działa, plik jest odrzucany (503): lepiej chwilowo nie
    przyjmować plików niż przyjąć niesprawdzony.

    Raises:
        HTTPException: 422, gdy wykryto zagrożenie, 503, gdy ClamAV jest niedostępny.
    """
    try:
        result = await antivirus.scan_bytes(data)
    except antivirus.ClamAVError:
        logger.exception("Antivirus unavailable, upload rejected")
        raise HTTPException(503, "Antivirus is unavailable, try again later!")

    if not result.clean:
        logger.warning("Upload rejected by antivirus: %s", result.signature)
        raise HTTPException(_ERROR_STATUS_CODE, "File rejected by antivirus!")
