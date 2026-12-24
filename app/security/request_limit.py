"""Limit rozmiaru żądania, sprawdzany w trakcie odbierania danych."""

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_TOO_LARGE = "Request body is too large!"


class RequestSizeLimitMiddleware:
    """Odrzuca (413) żądania z body większym niż ``max_bytes``.

    FastAPI wczytuje całe body, zanim sprawdzi zależności (autoryzację, limity), a pliki
    zapisuje przy tym na dysku. Bez tego limitu każdy mógłby bez logowania zapełnić dysk.
    """

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        length = Headers(scope=scope).get("content-length", "")
        if length.isdecimal() and int(length) > self.max_bytes:
            await JSONResponse({"detail": _TOO_LARGE}, 413)(scope, receive, send)
            return

        received = 0

        async def limited_receive() -> Message:
            # Content-Length może nie być (chunked), więc liczymy też odebrane bajty.
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > self.max_bytes:
                raise HTTPException(413, _TOO_LARGE)
            return message

        await self.app(scope, limited_receive, send)
