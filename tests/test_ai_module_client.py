"""Testy klienta modułu AI na atrapie transportu ``httpx`` (bez działającego modułu AI)."""

from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from app.clients.ai_module import (
    AIModuleClient,
    AIServiceError,
    AIServiceResponseError,
    connect_ai_module_client,
)
from app.config import settings


def _client(handler) -> AIModuleClient:
    transport = httpx.MockTransport(handler)
    return AIModuleClient(httpx.AsyncClient(transport=transport, base_url="http://ai"))


@pytest.mark.asyncio
async def test_process_cv_sends_form_with_file() -> None:
    user_uuid, file_uuid = uuid4(), uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"skills": ["Python"]})

    result = await _client(handler).process_cv(user_uuid, file_uuid, "cv.pdf", b"%PDF-1.7")

    assert result == {"skills": ["Python"]}
    request = seen[0]
    assert request.method == "POST"
    assert request.url.path == "/cvs/process"
    body = request.read()
    assert str(user_uuid).encode() in body
    assert str(file_uuid).encode() in body
    assert b'filename="cv.pdf"' in body


@pytest.mark.asyncio
async def test_save_cv_sends_json() -> None:
    user_uuid, file_uuid = uuid4(), uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"status": "CV added to the queue!"})

    await _client(handler).save_cv(user_uuid, file_uuid, ["Backend"], ["Python"], "0-2")

    assert seen[0].url.path == "/cvs/save"
    assert httpx.Response(200, content=seen[0].read()).json() == {
        "user_uuid": str(user_uuid),
        "file_uuid": str(file_uuid),
        "job_categories": ["Backend"],
        "skills": ["Python"],
        "experience": "0-2",
    }


@pytest.mark.asyncio
async def test_error_response_carries_status_and_detail() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": "Inappropriate content!"})

    with pytest.raises(AIServiceResponseError) as exc_info:
        await _client(handler).save_cv(uuid4(), uuid4(), [], [], "0")

    assert exc_info.value.status_code == 422
    assert exc_info.value.detail == "Inappropriate content!"


@pytest.mark.asyncio
async def test_error_response_without_json_uses_reason() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="Bad Gateway")

    with pytest.raises(AIServiceResponseError) as exc_info:
        await _client(handler).delete_cv(uuid4(), uuid4())

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == "Bad Gateway"


@pytest.mark.asyncio
async def test_connection_error_raises_service_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    with pytest.raises(AIServiceError):
        await _client(handler).process_cv(uuid4(), uuid4(), "cv.pdf", b"%PDF-")


@pytest.mark.asyncio
async def test_delete_all_cvs_calls_delete_all() -> None:
    user_uuid = uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json="2 files successfully deleted!")

    await _client(handler).delete_all_cvs(user_uuid)

    assert seen[0].method == "DELETE"
    assert seen[0].url.path == f"/cvs/delete_all/{user_uuid}"


@pytest.mark.asyncio
async def test_delete_all_cvs_without_cvs_is_not_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "Files not found!"})

    await _client(handler).delete_all_cvs(uuid4())


@pytest.mark.asyncio
async def test_delete_all_cvs_server_error_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"detail": "Internal Server Error"})

    with pytest.raises(AIServiceResponseError):
        await _client(handler).delete_all_cvs(uuid4())


@pytest.mark.asyncio
async def test_process_offer_sends_json() -> None:
    company_uuid, offer_uuid = uuid4(), uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"skills_required": ["Python"]})

    result = await _client(handler).process_offer(company_uuid, offer_uuid, "Dev", "Opis")

    assert result == {"skills_required": ["Python"]}
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/offers/process"
    assert httpx.Response(200, content=seen[0].read()).json() == {
        "company_uuid": str(company_uuid),
        "offer_uuid": str(offer_uuid),
        "title": "Dev",
        "description": "Opis",
    }


@pytest.mark.asyncio
async def test_save_offer_sends_json() -> None:
    company_uuid, offer_uuid = uuid4(), uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"status": "Offer added to the queue!"})

    active_from = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
    expires_at = datetime(2027, 1, 20, 9, 0, tzinfo=UTC)

    details = {"work_mode": "remote", "city": None, "salary_min": "1000.00"}

    await _client(handler).save_offer(
        company_uuid,
        offer_uuid,
        ["Backend"],
        ["Python"],
        ["Docker"],
        None,
        active_from,
        expires_at,
        details,
    )

    assert seen[0].url.path == "/offers/save"
    assert httpx.Response(200, content=seen[0].read()).json() == {
        "company_uuid": str(company_uuid),
        "offer_uuid": str(offer_uuid),
        "job_categories": ["Backend"],
        "skills_required": ["Python"],
        "skills_optional": ["Docker"],
        "experience": None,
        "active_from": "2026-12-20T09:00:00+00:00",
        "expires_at": "2027-01-20T09:00:00+00:00",
        "details": details,
    }


@pytest.mark.asyncio
async def test_set_offer_details_sends_full_copy() -> None:
    company_uuid, offer_uuid = uuid4(), uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json="ok")

    await _client(handler).set_offer_details(company_uuid, offer_uuid, {"city": "Kraków"})

    assert (seen[0].method, seen[0].url.path) == ("PUT", f"/offers/details/{offer_uuid}")
    assert httpx.Response(200, content=seen[0].read()).json() == {
        "company_uuid": str(company_uuid),
        "details": {"city": "Kraków"},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["set_active", "set_inactive"])
async def test_set_cv_status_sends_user_in_form(action) -> None:
    user_uuid, file_uuid = uuid4(), uuid4()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json="ok")

    ai_client = _client(handler)
    method = ai_client.set_cv_active if action == "set_active" else ai_client.set_cv_inactive
    await method(user_uuid, file_uuid)

    assert requests[0].method == "PUT"
    assert requests[0].url.path == f"/cvs/{action}/{file_uuid}"
    assert requests[0].content.decode() == f"user_uuid={user_uuid}"


@pytest.mark.asyncio
async def test_set_offer_inactive_sends_company_in_form() -> None:
    company_uuid, offer_uuid = uuid4(), uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json="inactive")

    await _client(handler).set_offer_inactive(company_uuid, offer_uuid)

    assert seen[0].method == "PUT"
    assert seen[0].url.path == f"/offers/set_inactive/{offer_uuid}"
    assert str(company_uuid).encode() in seen[0].read()


@pytest.mark.asyncio
async def test_set_offer_period_sends_only_given_dates() -> None:
    company_uuid, offer_uuid = uuid4(), uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json="ok")

    client = _client(handler)
    await client.set_offer_period(
        company_uuid, offer_uuid, expires_at=datetime(2027, 2, 1, 12, 0, tzinfo=UTC)
    )
    await client.set_offer_period(
        company_uuid, offer_uuid, active_from=datetime(2027, 1, 5, 8, 0, tzinfo=UTC)
    )

    assert {(r.method, r.url.path) for r in seen} == {("PUT", f"/offers/period/{offer_uuid}")}
    bodies = [httpx.Response(200, content=r.read()).json() for r in seen]
    assert bodies == [
        {"company_uuid": str(company_uuid), "expires_at": "2027-02-01T12:00:00+00:00"},
        {"company_uuid": str(company_uuid), "active_from": "2027-01-05T08:00:00+00:00"},
    ]


@pytest.mark.asyncio
async def test_delete_offer_sends_company_in_form() -> None:
    company_uuid, offer_uuid = uuid4(), uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json="deleted")

    await _client(handler).delete_offer(company_uuid, offer_uuid)

    assert seen[0].method == "DELETE"
    assert seen[0].url.path == f"/offers/delete/{offer_uuid}"
    assert str(company_uuid).encode() in seen[0].read()


@pytest.mark.asyncio
async def test_delete_all_offers_calls_delete_all() -> None:
    company_uuid = uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json="2 offers deleted")

    await _client(handler).delete_all_offers(company_uuid)

    assert seen[0].method == "DELETE"
    assert seen[0].url.path == f"/offers/delete_all/{company_uuid}"


@pytest.mark.asyncio
async def test_delete_all_offers_without_offers_is_not_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "Offers not found!"})

    await _client(handler).delete_all_offers(uuid4())


@pytest.mark.asyncio
async def test_delete_all_offers_server_error_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"detail": "Internal Server Error"})

    with pytest.raises(AIServiceResponseError):
        await _client(handler).delete_all_offers(uuid4())


@pytest.mark.asyncio
async def test_attribute_reads_use_owner_in_path() -> None:
    owner, record = uuid4(), uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"skills": []})

    client = _client(handler)
    await client.get_cv_attributes(owner, record)
    await client.get_offer_attributes(owner, record)

    assert [(r.method, r.url.path) for r in seen] == [
        ("GET", f"/cvs/attributes/{owner}/{record}"),
        ("GET", f"/offers/attributes/{owner}/{record}"),
    ]


@pytest.mark.asyncio
async def test_save_status_paths() -> None:
    record = uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"status": "queued"})

    client = _client(handler)
    assert await client.get_cv_save_status(record) == {"status": "queued"}
    assert await client.get_offer_save_status(record) == {"status": "queued"}

    assert [(r.method, r.url.path) for r in seen] == [
        ("GET", f"/cvs/status/{record}"),
        ("GET", f"/offers/status/{record}"),
    ]


@pytest.mark.asyncio
async def test_match_paths() -> None:
    owner, offer, user, cv = uuid4(), uuid4(), uuid4(), uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    client = _client(handler)
    await client.get_cv_matches(user, limit=10, offset=0, exclude_offer_uuids=[])
    await client.get_offer_matches(owner, offer, limit=10, offset=0, exclude_user_uuids=[])
    await client.score_cv(owner, offer, user, cv)

    assert [(r.method, r.url.path) for r in seen] == [
        ("POST", f"/matches/cvs/{user}"),
        ("POST", f"/matches/offers/{owner}/{offer}"),
        ("POST", f"/matches/offers/{owner}/{offer}/score"),
    ]


@pytest.mark.asyncio
async def test_attribute_updates_send_ids_and_only_changes() -> None:
    owner, record = uuid4(), uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    client = _client(handler)
    await client.update_cv_attributes(owner, record, {"skills": ["Go"]})
    await client.update_offer_attributes(owner, record, {"experience": None})

    cv_request, offer_request = seen
    assert (cv_request.method, cv_request.url.path) == ("PATCH", "/cvs/attributes")
    assert httpx.Response(200, content=cv_request.read()).json() == {
        "user_uuid": str(owner),
        "file_uuid": str(record),
        "skills": ["Go"],
    }
    assert (offer_request.method, offer_request.url.path) == ("PATCH", "/offers/attributes")
    assert httpx.Response(200, content=offer_request.read()).json() == {
        "company_uuid": str(owner),
        "offer_uuid": str(record),
        "experience": None,
    }


@pytest.mark.asyncio
async def test_search_offers_sends_filters_and_paging() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"total": 1, "items": [{"offer_uuid": str(uuid4())}]})

    result = await _client(handler).search_offers(
        {
            "skills": ["python", "sql"],
            "city": "Kraków",
            "experience": None,
            "work_mode": [],
            "salary_min": "12000",
        },
        limit=20,
        offset=40,
    )

    assert result["total"] == 1
    assert seen[0].method == "GET"
    assert seen[0].url.path == "/search/offers"
    # Listy jako powtórzony parametr, a None i puste listy pominięte.
    assert seen[0].url.params.multi_items() == [
        ("limit", "20"),
        ("offset", "40"),
        ("skills", "python"),
        ("skills", "sql"),
        ("city", "Kraków"),
        ("salary_min", "12000"),
    ]


@pytest.mark.asyncio
async def test_connected_client_sends_api_key(monkeypatch) -> None:
    seen: list[httpx.Request] = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)

    async with connect_ai_module_client() as client:
        await client.get_constants()

    assert seen[0].headers["X-Internal-Api-Key"] == settings.ai_api_key.get_secret_value()


@pytest.mark.asyncio
async def test_rejected_api_key_is_not_passed_as_response_error() -> None:
    """Inaczej użytkownik dostałby 401, jakby wygasło jego logowanie."""
    client = _client(lambda _: httpx.Response(401, json={"detail": "Invalid API key!"}))

    with pytest.raises(AIServiceError) as error:
        await client.get_constants()

    assert not isinstance(error.value, AIServiceResponseError)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 503])
async def test_health_returns_checks_also_when_some_fail(status) -> None:
    checks = {"database": "ok", "llm": "ok" if status == 200 else "error"}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/health/"
        return httpx.Response(status, json={"status": "?", "checks": checks})

    assert await _client(handler).get_health() == checks


@pytest.mark.asyncio
@pytest.mark.parametrize("body", ["Bad Gateway", "[]", "{}"])
async def test_health_without_checks_is_an_error(body) -> None:
    client = _client(lambda request: httpx.Response(502, text=body))

    with pytest.raises(AIServiceError):
        await client.get_health()


def _dropping_client(failures: int) -> tuple[AIModuleClient, list[str]]:
    """Klient, któremu moduł AI zrywa pierwsze ``failures`` połączeń, i lista żądań."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        if len(seen) <= failures:
            raise httpx.ReadError("")
        return httpx.Response(200, json={"total": 0})

    return _client(handler), seen


@pytest.mark.asyncio
async def test_get_is_repeated_once_after_dropped_connection() -> None:
    client, seen = _dropping_client(failures=1)
    assert await client.get_constants() == {"total": 0}
    assert seen == ["GET", "GET"]

    client, seen = _dropping_client(failures=2)
    with pytest.raises(AIServiceError):
        await client.get_constants()
    assert seen == ["GET", "GET"]


@pytest.mark.asyncio
async def test_write_is_not_repeated_after_dropped_connection() -> None:
    """Zapis mógł się wykonać, zanim połączenie padło."""
    client, seen = _dropping_client(failures=1)

    with pytest.raises(AIServiceError):
        await client.save_cv(uuid4(), uuid4(), [], [], "0")

    assert seen == ["POST"]
