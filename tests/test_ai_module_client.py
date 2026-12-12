"""Testy klienta modułu AI na atrapie transportu ``httpx`` (bez działającego modułu AI)."""

from uuid import uuid4

import httpx
import pytest

from app.ai_module_client import AIModuleClient, AIServiceError, AIServiceResponseError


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
