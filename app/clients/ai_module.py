"""Asynchroniczny klient HTTP modułu AI (``jobboard``) przez ``httpx``.

Moduł AI wyciąga z CV i ofert atrybuty (kategorie, skille, doświadczenie), trzyma
je z embeddingami i liczy dopasowania CV do ofert. Identyfikatory (``user_uuid``,
``file_uuid``, ``company_uuid``, ``offer_uuid``) nadaje backend. Klient powstaje raz przy starcie aplikacji
(``connect_ai_module_client`` w ``lifespan``) i jest dostępny w endpointach przez
zależność ``get_ai_module_client``.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any
from uuid import UUID

import httpx

from app.config import settings
from app.resources.constants import AI_HEALTH_TIMEOUT_SECONDS


class AIServiceError(Exception):
    """Moduł AI jest niedostępny, nie odpowiedział w czasie albo odrzucił klucz API."""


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
    """Wywołania endpointów modułu AI.

    Każdy błąd połączenia i odrzucony klucz API (401) jest zamieniany na ``AIServiceError``,
    a inna odpowiedź z błędem na ``AIServiceResponseError``, żeby reszta aplikacji nie zależała od ``httpx``.
    """

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        try:
            try:
                response = await self._client.request(method, url, **kwargs)
            except httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError:
                # Moduł AI zamknął połączenie, np. przy restarcie. Odczyt można bezpiecznie
                # powtórzyć; zapis mógł się już wykonać.
                if method != "GET":
                    raise
                response = await self._client.request(method, url, **kwargs)
        except httpx.HTTPError as e:
            raise AIServiceError(f"AI service connection error: {e}") from e

        try:
            body = response.json()
        except ValueError:
            body = None

        # Zły klucz API to błąd konfiguracji serwera. Jako AIServiceResponseError 401 trafiłoby
        # do użytkownika i wyglądało jak wygasłe logowanie.
        if response.status_code == 401:
            raise AIServiceError("AI service rejected the API key, check AI_API_KEY in both .env")

        if response.is_error:
            detail = body.get("detail") if isinstance(body, dict) else None
            raise AIServiceResponseError(response.status_code, detail or response.reason_phrase)
        return body

    async def get_constants(self) -> dict[str, Any]:
        """Pobiera listy i limity atrybutów CV i ofert (``GET /constants``).

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy odpowiedział błędem.
        """
        return await self._request("GET", "/constants")

    async def get_health(self) -> dict[str, str]:
        """Zwraca wyniki sprawdzeń usług modułu AI (``GET /health/``).

        503 z wynikami to normalna odpowiedź: moduł działa, ale któraś z jego usług nie.

        Raises:
            AIServiceError: Gdy moduł AI nie odpowiada albo odpowiedział bez wyników.
        """
        try:
            response = await self._client.get("/health/", timeout=AI_HEALTH_TIMEOUT_SECONDS)
            checks = response.json()["checks"]
        except httpx.HTTPError as e:
            raise AIServiceError(f"AI service connection error: {e}") from e
        except (ValueError, KeyError, TypeError) as e:
            raise AIServiceError("AI service returned an unexpected health response") from e
        return checks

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

    async def get_cv_save_status(self, file_uuid: UUID) -> dict[str, Any]:
        """Zwraca stan zapisu CV zleconego przez ``/save`` (``GET /cvs/status/{file_uuid}``).

        Moduł AI nie sprawdza właściciela, więc trzeba to zrobić przed wywołaniem.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma ani rekordu, ani zadania zapisu (404).
        """
        return await self._request("GET", f"/cvs/status/{file_uuid}")

    async def get_cv_attributes(self, user_uuid: UUID, file_uuid: UUID) -> dict[str, Any]:
        """Zwraca atrybuty zapisanego CV (``GET /cvs/attributes/{user_uuid}/{file_uuid}``).

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma takiego CV (404).
        """
        return await self._request("GET", f"/cvs/attributes/{user_uuid}/{file_uuid}")

    async def update_cv_attributes(
        self, user_uuid: UUID, file_uuid: UUID, changes: dict[str, Any]
    ) -> dict[str, Any]:
        """Zmienia atrybuty CV przez ``PATCH /cvs/attributes`` i zwraca je po zmianie.

        Args:
            changes: Tylko zmieniane pola (``job_categories``, ``skills``, ``experience``).

        Moduł AI usuwa dotychczasowe dopasowania CV i zleca ich ponowne policzenie.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma takiego CV (404) albo odrzucił atrybuty (422).
        """
        return await self._request(
            "PATCH",
            "/cvs/attributes",
            json={"user_uuid": str(user_uuid), "file_uuid": str(file_uuid)} | changes,
        )

    async def set_cv_active(self, user_uuid: UUID, file_uuid: UUID) -> None:
        """Aktywuje CV w module AI (``PUT /cvs/set_active/{file_uuid}``).

        Pozostałe CV użytkownika są dezaktywowane. Moduł AI zleca policzenie
        brakujących dopasowań.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma takiego CV (404).
        """
        await self._request(
            "PUT", f"/cvs/set_active/{file_uuid}", data={"user_uuid": str(user_uuid)}
        )

    async def set_cv_inactive(self, user_uuid: UUID, file_uuid: UUID) -> None:
        """Dezaktywuje CV w module AI (``PUT /cvs/set_inactive/{file_uuid}``).

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma takiego CV (404).
        """
        await self._request(
            "PUT", f"/cvs/set_inactive/{file_uuid}", data={"user_uuid": str(user_uuid)}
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

    async def process_offer(
        self, company_uuid: UUID, offer_uuid: UUID, title: str, description: str
    ) -> dict[str, Any]:
        """Wysyła treść oferty do ``POST /offers/process`` i zwraca szkic atrybutów.

        Moduł AI moderuje tytuł i opis, wyciąga przez LLM kategorie, skille wymagane
        i opcjonalne oraz doświadczenie, a treść trzyma jako szkic czekający na ``save_offer``.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy odrzucił ofertę (422 przy niedozwolonej treści,
                409, gdy oferta o tym ``offer_uuid`` już istnieje).
        """
        return await self._request(
            "POST",
            "/offers/process",
            json={
                "company_uuid": str(company_uuid),
                "offer_uuid": str(offer_uuid),
                "title": title,
                "description": description,
            },
        )

    async def save_offer(
        self,
        company_uuid: UUID,
        offer_uuid: UUID,
        job_categories: list[str],
        skills_required: list[str],
        skills_optional: list[str],
        experience: str | None,
        active_from: datetime,
        expires_at: datetime,
        details: dict[str, Any],
    ) -> dict[str, Any]:
        """Zatwierdza atrybuty szkicu oferty przez ``POST /offers/save``.

        Sukces oznacza przyjęcie do kolejki: oferta pojawia się w module AI chwilę
        później jako aktywna i wtedy liczone są dopasowania. Kandydaci widzą ją tam
        (dopasowania, wyszukiwarka) tylko od ``active_from`` do ``expires_at``.

        Args:
            details: Kopia pól oferty do filtrowania w wyszukiwarce
                (zob. ``app.services.employer_offers.offer_details``).

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy odrzucił atrybuty (422), nie ma szkicu (404)
                albo oferta już istnieje lub jest zapisywana (409).
        """
        return await self._request(
            "POST",
            "/offers/save",
            json={
                "company_uuid": str(company_uuid),
                "offer_uuid": str(offer_uuid),
                "job_categories": job_categories,
                "skills_required": skills_required,
                "skills_optional": skills_optional,
                "experience": experience,
                "active_from": active_from.isoformat(),
                "expires_at": expires_at.isoformat(),
                "details": details,
            },
        )

    async def set_offer_details(
        self, company_uuid: UUID, offer_uuid: UUID, details: dict[str, Any]
    ) -> None:
        """Podmienia kopię pól oferty w module AI (``PUT /offers/details/{offer_uuid}``).

        Wysyłany jest zawsze komplet pól, więc powtórzenie niczego nie psuje.
        Dopasowania nie są liczone od nowa (pola służą tylko do filtrowania).

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma takiej oferty (404) albo odrzucił pola (422).
        """
        await self._request(
            "PUT",
            f"/offers/details/{offer_uuid}",
            json={"company_uuid": str(company_uuid), "details": details},
        )

    async def search_offers(
        self, filters: dict[str, Any], *, limit: int, offset: int
    ) -> dict[str, Any]:
        """Wyszukuje widoczne oferty przez ``GET /search/offers``.

        Zwraca ``{"total": ..., "items": [...]}``: liczbę wszystkich pasujących ofert
        i stronę od ``offset``. Tylko oferty aktywne i w okresie publikacji, posortowane
        po trafności przy wyszukiwaniu po skillach, a bez nich od najnowszych. Pozycje
        mają ``offer_uuid``, ``company_uuid``, ``title``, ``job_categories``,
        ``skills_required`` i ``experience``.

        Args:
            filters: Filtry wyszukiwarki (``skills``, ``categories``, ``experience``,
                ``work_mode``, ``city``, ``contract_type``, ``salary_*``). Listy są
                wysyłane jako powtórzony parametr, a ``None`` i puste listy pomijane.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy odrzucił filtry (422, np. nieznana kategoria).
        """
        params: list[tuple[str, str]] = [("limit", str(limit)), ("offset", str(offset))]
        for name, value in filters.items():
            values = value if isinstance(value, list) else [value]
            params += [(name, str(item)) for item in values if item is not None]
        return await self._request("GET", "/search/offers", params=params)

    async def get_offer_save_status(self, offer_uuid: UUID) -> dict[str, Any]:
        """Zwraca stan zapisu oferty zleconego przez ``/save`` (``GET /offers/status/{offer_uuid}``).

        Moduł AI nie sprawdza właściciela, więc trzeba to zrobić przed wywołaniem.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma ani rekordu, ani zadania zapisu (404).
        """
        return await self._request("GET", f"/offers/status/{offer_uuid}")

    async def get_offer_attributes(self, company_uuid: UUID, offer_uuid: UUID) -> dict[str, Any]:
        """Zwraca atrybuty zapisanej oferty (``GET /offers/attributes/{company_uuid}/{offer_uuid}``).

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma takiej oferty (404).
        """
        return await self._request("GET", f"/offers/attributes/{company_uuid}/{offer_uuid}")

    async def update_offer_attributes(
        self, company_uuid: UUID, offer_uuid: UUID, changes: dict[str, Any]
    ) -> dict[str, Any]:
        """Zmienia treść i atrybuty oferty przez ``PATCH /offers/attributes``.

        Args:
            changes: Tylko zmieniane pola (``title``, ``description``, ``job_categories``,
                ``skills_required``, ``skills_optional``, ``experience``). Jawne
                ``experience: None`` usuwa wymaganie doświadczenia.

        Moduł AI moderuje zmieniony tekst, usuwa dotychczasowe dopasowania oferty
        i zleca ich ponowne policzenie.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma takiej oferty (404) albo odrzucił zmiany (422).
        """
        return await self._request(
            "PATCH",
            "/offers/attributes",
            json={"company_uuid": str(company_uuid), "offer_uuid": str(offer_uuid)} | changes,
        )

    async def get_cv_matches(
        self, user_uuid: UUID, *, limit: int, offset: int, exclude_offer_uuids: list[UUID]
    ) -> dict[str, Any]:
        """Zwraca policzone dopasowania widocznych ofert do aktywnego CV, od najlepszych.

        Wywołuje ``POST /matches/cvs/{user_uuid}``.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy użytkownik nie ma tam aktywnego CV (404).
        """
        return await self._request(
            "POST",
            f"/matches/cvs/{user_uuid}",
            json={
                "limit": limit,
                "offset": offset,
                "exclude_offer_uuids": [str(o) for o in exclude_offer_uuids],
            },
        )

    async def get_offer_matches(
        self,
        company_uuid: UUID,
        offer_uuid: UUID,
        *,
        limit: int,
        offset: int,
        exclude_user_uuids: list[UUID],
    ) -> dict[str, Any]:
        """Zwraca policzone dopasowania aktywnych CV do oferty, od najlepszych.

        Wywołuje ``POST /matches/offers/{company_uuid}/{offer_uuid}``. Wynik zawiera
        identyfikatory kandydatów, których nie wolno przekazywać pracodawcy.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma takiej oferty (404).
        """
        return await self._request(
            "POST",
            f"/matches/offers/{company_uuid}/{offer_uuid}",
            json={
                "limit": limit,
                "offset": offset,
                "exclude_user_uuids": [str(u) for u in exclude_user_uuids],
            },
        )

    async def score_cv(
        self, company_uuid: UUID, offer_uuid: UUID, user_uuid: UUID, file_uuid: UUID
    ) -> dict[str, Any]:
        """Liczy dopasowanie CV do oferty (``POST /matches/offers/{company_uuid}/{offer_uuid}/score``).

        Działa też dla nieaktywnego CV i dla CV, które nie spełnia wymagań oferty.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma oferty albo CV, także jeszcze (404), mają
                embeddingi innego modelu (409) albo CV nie ma skilli (422).
        """
        return await self._request(
            "POST",
            f"/matches/offers/{company_uuid}/{offer_uuid}/score",
            json={"user_uuid": str(user_uuid), "file_uuid": str(file_uuid)},
        )

    async def set_offer_active(self, company_uuid: UUID, offer_uuid: UUID) -> None:
        """Aktywuje ofertę w module AI (``PUT /offers/set_active/{offer_uuid}``).

        Moduł AI zleca policzenie brakujących dopasowań.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma takiej oferty (404).
        """
        await self._request(
            "PUT", f"/offers/set_active/{offer_uuid}", data={"company_uuid": str(company_uuid)}
        )

    async def set_offer_inactive(self, company_uuid: UUID, offer_uuid: UUID) -> None:
        """Dezaktywuje ofertę w module AI (``PUT /offers/set_inactive/{offer_uuid}``).

        Nieaktywna oferta znika z dopasowań i wyszukiwarki, a jej wyniki dopasowań
        są usuwane po ``MATCH_RETENTION_DAYS`` dniach.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma takiej oferty (404).
        """
        await self._request(
            "PUT", f"/offers/set_inactive/{offer_uuid}", data={"company_uuid": str(company_uuid)}
        )

    async def set_offer_period(
        self,
        company_uuid: UUID,
        offer_uuid: UUID,
        *,
        active_from: datetime | None = None,
        expires_at: datetime | None = None,
    ) -> None:
        """Zmienia początek i/lub koniec publikacji oferty (``PUT /offers/period/{offer_uuid}``).

        Wysyłane są tylko podane daty. Moduł AI zleca przeliczenie dopasowań, bo wyniki
        wygasłej oferty mogły zostać usunięte.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma takiej oferty (404) albo po zmianie
                koniec nie byłby po początku (422).
        """
        body: dict[str, str] = {"company_uuid": str(company_uuid)}
        if active_from is not None:
            body["active_from"] = active_from.isoformat()
        if expires_at is not None:
            body["expires_at"] = expires_at.isoformat()
        await self._request("PUT", f"/offers/period/{offer_uuid}", json=body)

    async def delete_offer(self, company_uuid: UUID, offer_uuid: UUID) -> None:
        """Usuwa ofertę z modułu AI (``DELETE /offers/delete/{offer_uuid}``).

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy nie ma takiej oferty (404).
        """
        await self._request(
            "DELETE", f"/offers/delete/{offer_uuid}", data={"company_uuid": str(company_uuid)}
        )

    async def delete_all_offers(self, company_uuid: UUID) -> None:
        """Usuwa wszystkie oferty firmy z modułu AI (``DELETE /offers/delete_all/{company_uuid}``).

        Moduł AI usuwa razem z ofertami powiązania ze skillami i wyniki dopasowań.
        Gdy firma nie ma tam żadnej oferty (404), nie ma czego usuwać i to nie jest błąd.

        Raises:
            AIServiceError: Gdy moduł AI jest niedostępny.
            AIServiceResponseError: Gdy odrzucił żądanie z innym kodem niż 404.
        """
        try:
            await self._request("DELETE", f"/offers/delete_all/{company_uuid}")
        except AIServiceResponseError as e:
            if e.status_code != 404:
                raise


@asynccontextmanager
async def connect_ai_module_client() -> AsyncGenerator[AIModuleClient]:
    """Otwiera klienta HTTP modułu AI na czas działania aplikacji i zamyka go przy wyjściu."""
    # Długi timeout odczytu: ``/cvs/process`` i ``/offers/process`` czekają na ekstrakcję atrybutów przez LLM.
    timeout = httpx.Timeout(settings.ai_timeout, connect=settings.ai_connect_timeout)
    headers = {"X-Internal-Api-Key": settings.ai_api_key.get_secret_value()}
    # Uvicorn w module AI zamyka bezczynne połączenie po 5 s, tyle samo co domyślnie httpx.
    # Backend musi je porzucić wcześniej, inaczej czasem trafia żądaniem w zamykane połączenie.
    limits = httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=2)
    async with httpx.AsyncClient(
        base_url=settings.ai_base_url, timeout=timeout, headers=headers, limits=limits
    ) as client:
        yield AIModuleClient(client)
