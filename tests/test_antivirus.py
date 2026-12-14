"""Testy klienta ClamAV na atrapie serwera clamd mówiącej protokołem INSTREAM."""

import asyncio
import io

import pytest
import pytest_asyncio
from fastapi import UploadFile

from app.clients import antivirus
from app.config import settings

# Fragment, którego obecność atrapa traktuje jako "wirusa"
_MARKER = b"EICAR-TEST"


async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    command = (await reader.readuntil(b"\0")).rstrip(b"\0")
    if command == b"zPING":
        writer.write(b"PONG\0")
    elif command == b"zINSTREAM":
        data = b""
        while length := int.from_bytes(await reader.readexactly(4), "big"):
            data += await reader.readexactly(length)
        if _MARKER in data:
            writer.write(b"stream: Win.Test.EICAR_HDB-1 FOUND\0")
        else:
            writer.write(b"stream: OK\0")
    else:
        writer.write(b"UNKNOWN COMMAND\0")
    await writer.drain()
    writer.close()


@pytest_asyncio.fixture
async def fake_clamd(monkeypatch):
    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(settings, "clamav_host", "127.0.0.1")
    monkeypatch.setattr(settings, "clamav_port", port)
    async with server:
        yield
    server.close()


@pytest.mark.asyncio
async def test_ping(fake_clamd) -> None:
    await antivirus.ping()


@pytest.mark.asyncio
async def test_scan_bytes_clean(fake_clamd) -> None:
    result = await antivirus.scan_bytes(b"zwykly plik" * 20_000)

    assert result == antivirus.ScanResult(clean=True)


@pytest.mark.asyncio
async def test_scan_bytes_infected(fake_clamd) -> None:
    result = await antivirus.scan_bytes(b"x" * 100_000 + _MARKER)

    assert result == antivirus.ScanResult(clean=False, signature="Win.Test.EICAR_HDB-1")


@pytest.mark.asyncio
async def test_scan_upload_rewinds_file(fake_clamd) -> None:
    content = b"cv" * 50_000 + _MARKER
    upload = UploadFile(io.BytesIO(content), filename="cv.pdf")

    result = await antivirus.scan_upload(upload)

    assert not result.clean
    assert await upload.read() == content


@pytest.mark.asyncio
async def test_connection_refused_raises(monkeypatch) -> None:
    # port 1 na localhost: brak nasłuchu, połączenie zostanie odrzucone
    monkeypatch.setattr(settings, "clamav_host", "127.0.0.1")
    monkeypatch.setattr(settings, "clamav_port", 1)

    with pytest.raises(antivirus.ClamAVError):
        await antivirus.ping()


def test_parse_error_response() -> None:
    with pytest.raises(antivirus.ClamAVError):
        antivirus._parse_scan_response("INSTREAM size limit exceeded. ERROR")
