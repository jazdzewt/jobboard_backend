"""Asynchroniczny klient HTTP modułu AI (``jobboard``) przez ``httpx``.

Moduł AI wyciąga z CV atrybuty (kategorie, skille, doświadczenie), trzyma CV
z embeddingami i liczy dopasowania do ofert. Identyfikatory (``user_uuid``,
``file_uuid``) nadaje backend. Klient powstaje raz przy starcie aplikacji
(``connect_ai_module_client`` w ``lifespan``) i jest dostępny w endpointach przez
zależność ``get_ai_module_client``.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import httpx

from app.config import settings


class AIServiceError(Exception):
    """Moduł AI jest niedostępny albo nie odpowiedział w czasie."""


class AIServiceResponseError(AIServiceError):
    """Moduł AI odrzucił żądanie (odpowiedź 4xx/5xx).

    Attributes:
        status_code: Kod HTTP odpowiedzi modułu AI.
        detail: Pole ``detail`` z odpowiedzi (napis albo lista błędów walidacji).
    """

    def __init__(self, status_code: int, detail: Any) -> None:
        super().__init__(f"AI service responded {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


class AIModuleClient:
    """Wywołania endpointów ``/cvs`` modułu AI.

    Każdy błąd połączenia jest zamieniany na ``AIServiceError``, a odpowiedź
    z błędem na ``AIServiceResponseError``, żeby reszta aplikacji nie zależała od ``httpx``.
    """

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        try:
            response = await self._client.request(method, url, **kwargs)
        except httpx.HTTPError as e:
            raise AIServiceError(f"AI service connection error: {e}") from e

        try:
            body = response.json()
        except ValueError:
            body = None

        if response.is_error:
            detail = body.get("detail") if isinstance(body, dict) else None
            raise AIServiceResponseError(response.status_code, detail or response.reason_phrase)
        return body

    async def process_cv(
        self, user_uuid: UUID, file_uuid: UUID, filename: str, data: bytes
    ) -> dict[str, Any]:
        """Wysyła PDF do ``POST /cvs/process`` i zwraca szkic atrybutów (``ProcessedCV``).

        Moduł AI trzyma zanonimizowany tekst CV jako szkic, który czeka na ``save_cv``.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy odrzucił plik (np. 422 przy niedozwolonej treści).
        """
        return await self._request(
            "POST",
            "/cvs/process",
            data={"user_uuid": str(user_uuid), "file_uuid": str(file_uuid)},
            files={"file": (filename, data, "application/pdf")},
        )

    async def save_cv(
        self,
        user_uuid: UUID,
        file_uuid: UUID,
        job_categories: list[str],
        skills: list[str],
        experience: str,
    ) -> dict[str, Any]:
        """Zatwierdza atrybuty szkicu przez ``POST /cvs/save``.

        Sukces oznacza przyjęcie do kolejki: CV pojawia się w module AI chwilę później
        i od razu staje się jego aktywnym CV.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy odrzucił atrybuty (422), nie ma szkicu (404)
                albo CV już istnieje lub jest zapisywane (409).
        """
        return await self._request(
            "POST",
            "/cvs/save",
            json={
                "user_uuid": str(user_uuid),
                "file_uuid": str(file_uuid),
                "job_categories": job_categories,
                "skills": skills,
                "experience": experience,
            },
        )

    async def delete_cv(self, user_uuid: UUID, file_uuid: UUID) -> None:
        """Usuwa CV z modułu AI (``DELETE /cvs/delete/{file_uuid}``).

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma takiego CV (404).
        """
        await self._request(
            "DELETE", f"/cvs/delete/{file_uuid}", data={"user_uuid": str(user_uuid)}
        )

    async def delete_all_cvs(self, user_uuid: UUID) -> None:
        """Usuwa wszystkie CV użytkownika z modułu AI (``DELETE /cvs/delete_all/{user_uuid}``).

        Moduł AI usuwa razem z CV powiązania ze skillami i wyniki dopasowań.
        Gdy użytkownik nie ma tam żadnego CV (404), nie ma czego usuwać i to nie jest błąd.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy odrzucił żądanie z innym kodem niż 404.
        """
        try:
            await self._request("DELETE", f"/cvs/delete_all/{user_uuid}")
        except AIServiceResponseError as e:
            if e.status_code != 404:
                raise


@asynccontextmanager
async def connect_ai_module_client() -> AsyncGenerator[AIModuleClient]:
    """Otwiera klienta HTTP modułu AI na czas działania aplikacji i zamyka go przy wyjściu."""
    # Długi timeout odczytu: ``/cvs/process`` czeka na ekstrakcję atrybutów przez LLM.
    timeout = httpx.Timeout(settings.ai_timeout, connect=settings.ai_connect_timeout)
    async with httpx.AsyncClient(base_url=settings.ai_base_url, timeout=timeout) as client:
        yield AIModuleClient(client)
