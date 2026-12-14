"""Asynchroniczny klient demona ClamAV (clamd) po TCP.

Używa poleceń ``PING`` i ``INSTREAM`` z protokołu clamd: plik jest wysyłany
porcjami (4-bajtowa długość big-endian + dane), a koniec strumienia oznacza
porcja o długości zero. Polecenia z prefiksem ``z`` kończą się bajtem ``\\0``.
"""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass

from fastapi import UploadFile

from app.config import settings

_CHUNK_SIZE = 64 * 1024


class ClamAVError(Exception):
    """Błąd komunikacji z clamd albo błąd zgłoszony przez clamd."""


@dataclass(frozen=True)
class ScanResult:
    """Wynik skanowania.

    Attributes:
        clean: ``True``, gdy nie wykryto zagrożenia.
        signature: Nazwa wykrytej sygnatury, gdy ``clean`` jest ``False``.
    """

    clean: bool
    signature: str | None = None


async def _send(command: bytes, chunks: AsyncIterator[bytes] | None = None) -> str:
    """Wysyła polecenie do clamd (opcjonalnie ze strumieniem danych) i zwraca odpowiedź."""
    try:
        async with asyncio.timeout(settings.clamav_timeout):
            reader, writer = await asyncio.open_connection(
                settings.clamav_host, settings.clamav_port
            )
            try:
                writer.write(b"z" + command + b"\0")
                if chunks is not None:
                    async for chunk in chunks:
                        writer.write(len(chunk).to_bytes(4, "big") + chunk)
                        await writer.drain()
                    writer.write((0).to_bytes(4, "big"))
                await writer.drain()
                response = await reader.readuntil(b"\0")
            finally:
                writer.close()
    except TimeoutError as e:
        raise ClamAVError("clamd did not respond in time") from e
    except (OSError, asyncio.IncompleteReadError) as e:
        raise ClamAVError(f"clamd connection error: {e}") from e

    return response.rstrip(b"\0").decode(errors="replace").strip()


def _parse_scan_response(response: str) -> ScanResult:
    """Zamienia odpowiedź ``stream: OK`` / ``stream: <sygnatura> FOUND`` na ``ScanResult``."""
    _, _, status = response.partition(": ")
    if status == "OK":
        return ScanResult(clean=True)
    if status.endswith(" FOUND"):
        return ScanResult(clean=False, signature=status.removesuffix(" FOUND"))
    raise ClamAVError(f"unexpected clamd response: {response}")


async def ping() -> None:
    """Sprawdza, czy clamd odpowiada.

    Raises:
        ClamAVError: Gdy clamd jest niedostępny albo odpowiedział inaczej niż ``PONG``.
    """
    response = await _send(b"PING")
    if response != "PONG":
        raise ClamAVError(f"unexpected clamd response: {response}")


async def scan_bytes(data: bytes) -> ScanResult:
    """Skanuje dane przekazane w pamięci.

    Raises:
        ClamAVError: Gdy skanowanie się nie powiodło.
    """

    async def chunks() -> AsyncIterator[bytes]:
        for i in range(0, len(data), _CHUNK_SIZE):
            yield data[i : i + _CHUNK_SIZE]

    return _parse_scan_response(await _send(b"INSTREAM", chunks()))


async def scan_upload(file: UploadFile) -> ScanResult:
    """Skanuje plik przesłany do endpointu, bez wczytywania go w całości do pamięci.

    Po skanowaniu przewija plik na początek, więc można go dalej zapisać.

    Raises:
        ClamAVError: Gdy skanowanie się nie powiodło.
    """

    async def chunks() -> AsyncIterator[bytes]:
        await file.seek(0)
        while chunk := await file.read(_CHUNK_SIZE):
            yield chunk

    try:
        return _parse_scan_response(await _send(b"INSTREAM", chunks()))
    finally:
        await file.seek(0)
