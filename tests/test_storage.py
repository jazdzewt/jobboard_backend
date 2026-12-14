"""Testy klienta magazynu plików (``app.clients.storage``) na atrapie klienta S3, bez SeaweedFS."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from app.clients.storage import Storage, StorageError, StorageObjectNotFoundError

BUCKET = "test-bucket"


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "Operation")


def _storage(**methods) -> tuple[Storage, MagicMock]:
    client = MagicMock()
    for name, mock in methods.items():
        setattr(client, name, mock)
    return Storage(client, BUCKET), client


@pytest.mark.asyncio
async def test_ensure_bucket_existing_does_not_create() -> None:
    storage, client = _storage(head_bucket=AsyncMock(), create_bucket=AsyncMock())

    await storage.ensure_bucket()

    client.head_bucket.assert_awaited_once_with(Bucket=BUCKET)
    client.create_bucket.assert_not_awaited()


@pytest.mark.asyncio
async def test_ensure_bucket_missing_creates_it() -> None:
    storage, client = _storage(
        head_bucket=AsyncMock(side_effect=_client_error("404")), create_bucket=AsyncMock()
    )

    await storage.ensure_bucket()

    client.create_bucket.assert_awaited_once_with(Bucket=BUCKET)


@pytest.mark.asyncio
async def test_ensure_bucket_access_denied_raises() -> None:
    storage, client = _storage(
        head_bucket=AsyncMock(side_effect=_client_error("403")), create_bucket=AsyncMock()
    )

    with pytest.raises(StorageError):
        await storage.ensure_bucket()
    client.create_bucket.assert_not_awaited()


@pytest.mark.asyncio
async def test_connection_error_becomes_storage_error() -> None:
    error = EndpointConnectionError(endpoint_url="http://localhost:8333")
    storage, _ = _storage(head_bucket=AsyncMock(side_effect=error))

    with pytest.raises(StorageError):
        await storage.ping()


@pytest.mark.asyncio
async def test_put_sends_object_to_bucket() -> None:
    storage, client = _storage(put_object=AsyncMock())

    await storage.put("cv/1.pdf", b"%PDF", "application/pdf")

    client.put_object.assert_awaited_once_with(
        Bucket=BUCKET, Key="cv/1.pdf", Body=b"%PDF", ContentType="application/pdf"
    )


@pytest.mark.asyncio
async def test_get_returns_object_content() -> None:
    body = MagicMock()
    body.__aenter__ = AsyncMock(return_value=body)
    body.__aexit__ = AsyncMock(return_value=None)
    body.read = AsyncMock(return_value=b"%PDF")
    storage, client = _storage(get_object=AsyncMock(return_value={"Body": body}))

    assert await storage.get("cv/1.pdf") == b"%PDF"
    client.get_object.assert_awaited_once_with(Bucket=BUCKET, Key="cv/1.pdf")


@pytest.mark.asyncio
async def test_get_missing_object_raises_not_found() -> None:
    storage, _ = _storage(get_object=AsyncMock(side_effect=_client_error("NoSuchKey")))

    with pytest.raises(StorageObjectNotFoundError):
        await storage.get("cv/missing.pdf")


@pytest.mark.asyncio
async def test_delete_removes_object() -> None:
    storage, client = _storage(delete_object=AsyncMock())

    await storage.delete("cv/1.pdf")

    client.delete_object.assert_awaited_once_with(Bucket=BUCKET, Key="cv/1.pdf")


@pytest.mark.asyncio
async def test_delete_prefix_removes_all_pages() -> None:
    storage, client = _storage(
        list_objects_v2=AsyncMock(
            side_effect=[
                {
                    "Contents": [{"Key": "cvs/u/1.pdf"}, {"Key": "cvs/u/2.pdf"}],
                    "IsTruncated": True,
                    "NextContinuationToken": "next",
                },
                {"Contents": [{"Key": "cvs/u/3.pdf"}], "IsTruncated": False},
            ]
        ),
        delete_object=AsyncMock(),
    )

    assert await storage.delete_prefix("cvs/u/") == 3

    assert client.list_objects_v2.await_args_list[1].kwargs == {
        "Bucket": BUCKET,
        "Prefix": "cvs/u/",
        "ContinuationToken": "next",
    }
    deleted = [call.kwargs["Key"] for call in client.delete_object.await_args_list]
    assert deleted == ["cvs/u/1.pdf", "cvs/u/2.pdf", "cvs/u/3.pdf"]


@pytest.mark.asyncio
async def test_delete_prefix_with_no_files_returns_zero() -> None:
    storage, client = _storage(
        list_objects_v2=AsyncMock(return_value={"KeyCount": 0, "IsTruncated": False}),
        delete_object=AsyncMock(),
    )

    assert await storage.delete_prefix("cvs/u/") == 0
    client.delete_object.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_prefix_error_raises_storage_error() -> None:
    storage, _ = _storage(
        list_objects_v2=AsyncMock(side_effect=EndpointConnectionError(endpoint_url="x"))
    )

    with pytest.raises(StorageError):
        await storage.delete_prefix("cvs/u/")
