"""Nagłówki bezpieczeństwa dodawane do każdej odpowiedzi."""

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_HEADERS = {
    # Przeglądarka nie zgaduje typu, więc nie potraktuje np. JSON-a jak HTML.
    "X-Content-Type-Options": "nosniff",
    # Odpowiedzi API nie da się osadzić w ramce na obcej stronie.
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    # Przeglądarki stosują HSTS tylko po HTTPS, więc lokalnie (HTTP) nic nie zmienia.
    "Strict-Transport-Security": "max-age=31536000",
}


class SecurityHeadersMiddleware:
    """Dodaje ``_HEADERS`` do odpowiedzi, które same ich nie ustawiły."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in _HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers if scope["type"] == "http" else send)
