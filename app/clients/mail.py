"""Wysyłanie maili przez SMTP (``aiosmtplib``).

Lokalnie maile łapie Mailpit (``docker-compose.yml``) i nic nie wychodzi na zewnątrz.
Na produkcji wystarczy ustawić w ``.env`` serwer SMTP dostawcy (``MAIL_*``).
"""

from email.message import EmailMessage

import aiosmtplib

from app.config import settings


class MailError(Exception):
    """Serwer pocztowy jest niedostępny albo odrzucił wiadomość."""


class MailClient:
    """Wysyła wiadomości, każdą w osobnym połączeniu."""

    async def send(self, to: str, subject: str, text: str, html: str) -> None:
        """Wysyła wiadomość w wersji tekstowej i HTML.

        Raises:
            MailError: Gdy nie udało się przekazać wiadomości serwerowi pocztowemu.
        """
        message = EmailMessage()
        message["From"] = settings.mail_from
        message["To"] = to
        message["Subject"] = subject
        message.set_content(text)
        message.add_alternative(html, subtype="html")

        password = settings.mail_password
        try:
            await aiosmtplib.send(
                message,
                hostname=settings.mail_server,
                port=settings.mail_port,
                username=settings.mail_username,
                password=password.get_secret_value() if password else None,
                use_tls=settings.mail_security == "tls",
                # Jawnie True/False: domyślnie biblioteka po cichu wysyła bez szyfrowania,
                # gdy serwer nie zgłasza STARTTLS.
                start_tls=settings.mail_security == "starttls",
                timeout=settings.mail_timeout,
            )
        except (aiosmtplib.SMTPException, OSError) as e:
            raise MailError(f"{type(e).__name__}: {e}") from e
