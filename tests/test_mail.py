"""Testy klienta poczty na małym serwerze SMTP uruchamianym w teście (bez Mailpita)."""

import asyncio
from email import message_from_bytes, policy
from email.message import EmailMessage

import pytest

from app.clients.mail import MailClient, MailError
from app.config import settings


async def _send_to_fake_server(monkeypatch, rcpt_reply: bytes = b"250 OK") -> list[bytes]:
    """Wysyła wiadomość do serwera, który zna tylko podstawowe komendy; zwraca jej treść."""
    received: list[bytes] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"220 test\r\n")
        while line := await reader.readline():
            command = line[:4].upper()
            if command == b"DATA":
                writer.write(b"354 go\r\n")
                received.append(await reader.readuntil(b"\r\n.\r\n"))
                writer.write(b"250 OK\r\n")
            elif command == b"RCPT":
                writer.write(rcpt_reply + b"\r\n")
            elif command == b"QUIT":
                writer.write(b"221 bye\r\n")
                break
            else:
                writer.write(b"250 OK\r\n")
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    monkeypatch.setattr(settings, "mail_server", "127.0.0.1")
    monkeypatch.setattr(settings, "mail_port", server.sockets[0].getsockname()[1])
    monkeypatch.setattr(settings, "mail_security", "none")
    monkeypatch.setattr(settings, "mail_username", None)
    async with server:
        await MailClient().send("jan@example.com", "Hasło", "Treść ąę", "<p>Treść ąę</p>")
    return received


@pytest.mark.asyncio
async def test_sends_text_and_html(monkeypatch) -> None:
    monkeypatch.setattr(settings, "mail_from", "JobBoard <noreply@jobboard.local>")

    (raw,) = await _send_to_fake_server(monkeypatch)

    message = message_from_bytes(raw.removesuffix(b".\r\n"), policy=policy.default)
    assert isinstance(message, EmailMessage)
    assert message["From"] == "JobBoard <noreply@jobboard.local>"
    assert message["To"] == "jan@example.com"
    assert message["Subject"] == "Hasło"
    text, html = message.get_body(("plain",)), message.get_body(("html",))
    assert text is not None and text.get_content().strip() == "Treść ąę"
    assert html is not None and html.get_content().strip() == "<p>Treść ąę</p>"


@pytest.mark.asyncio
async def test_rejected_recipient_raises(monkeypatch) -> None:
    with pytest.raises(MailError):
        await _send_to_fake_server(monkeypatch, rcpt_reply=b"550 no such user")


@pytest.mark.asyncio
async def test_server_down_raises(monkeypatch) -> None:
    server = await asyncio.start_server(lambda *_: None, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()
    monkeypatch.setattr(settings, "mail_server", "127.0.0.1")
    monkeypatch.setattr(settings, "mail_port", port)

    with pytest.raises(MailError):
        await MailClient().send("jan@example.com", "a", "b", "c")
