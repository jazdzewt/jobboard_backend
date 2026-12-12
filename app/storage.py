"""Magazyn plików (CV) w SeaweedFS przez jego API zgodne z S3 (``aiobotocore``).

Korzystamy tylko z S3, więc SeaweedFS można później zamienić na inny magazyn
zgodny z S3 (MinIO, AWS S3) bez zmian w kodzie, wystarczy zmienić ``S3_*`` w ``.env``.
Klient powstaje raz przy starcie aplikacji (``open_storage`` w ``lifespan``)
i jest dostępny w endpointach przez zależność ``get_storage``.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from aiobotocore.config import AioConfig
from aiobotocore.session import get_session
from botocore.exceptions import BotoCoreError, ClientError

from app.config import settings

# Kody błędów S3 oznaczające brak obiektu albo bucketu (``head_*`` zwracają samo "404").
_NOT_FOUND_CODES = {"404", "NoSuchKey", "NoSuchBucket", "NotFound"}


class StorageError(Exception):
    """Błąd komunikacji z magazynem plików albo błąd zgłoszony przez magazyn."""


class StorageObjectNotFoundError(StorageError):
    """W magazynie nie ma obiektu o podanym kluczu."""


def _is_not_found(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") in _NOT_FOUND_CODES


class Storage:
    """Operacje na plikach w jednym buckecie.

    Każdy błąd S3 lub połączenia jest zamieniany na ``StorageError``, żeby reszta
    aplikacji nie zależała od wyjątków ``botocore``.
    """

    def __init__(self, client: Any, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    async def ensure_bucket(self) -> None:
        """Tworzy bucket, jeśli jeszcze nie istnieje.

        Raises:
            StorageError: Gdy magazyn jest niedostępny albo odrzucił żądanie.
        """
        try:
            await self._client.head_bucket(Bucket=self._bucket)
        except ClientError as e:
            if not _is_not_found(e):
                raise StorageError(f"storage error: {e}") from e
            try:
                await self._client.create_bucket(Bucket=self._bucket)
            except (ClientError, BotoCoreError) as create_error:
                raise StorageError(f"storage error: {create_error}") from create_error
        except BotoCoreError as e:
            raise StorageError(f"storage connection error: {e}") from e

    async def ping(self) -> None:
        """Sprawdza, czy magazyn odpowiada i bucket istnieje.

        Raises:
            StorageError: Gdy magazyn jest niedostępny albo nie ma bucketu.
        """
        try:
            await self._client.head_bucket(Bucket=self._bucket)
        except (ClientError, BotoCoreError) as e:
            raise StorageError(f"storage error: {e}") from e

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        """Zapisuje plik pod ``key``; istniejący obiekt o tym kluczu jest nadpisywany.

        Raises:
            StorageError: Gdy zapis się nie powiódł.
        """
        try:
            await self._client.put_object(
                Bucket=self._bucket, Key=key, Body=data, ContentType=content_type
            )
        except (ClientError, BotoCoreError) as e:
            raise StorageError(f"storage error: {e}") from e

    async def get(self, key: str) -> bytes:
        """Zwraca zawartość pliku spod ``key``.

        Raises:
            StorageObjectNotFoundError: Gdy nie ma obiektu o tym kluczu.
            StorageError: Przy innym błędzie odczytu.
        """
        try:
            response = await self._client.get_object(Bucket=self._bucket, Key=key)
            async with response["Body"] as stream:
                return await stream.read()
        except ClientError as e:
            if _is_not_found(e):
                raise StorageObjectNotFoundError(key) from e
            raise StorageError(f"storage error: {e}") from e
        except BotoCoreError as e:
            raise StorageError(f"storage connection error: {e}") from e

    async def delete(self, key: str) -> None:
        """Usuwa plik spod ``key``. Brak obiektu nie jest błędem (tak działa S3).

        Raises:
            StorageError: Gdy usunięcie się nie powiodło.
        """
        try:
            await self._client.delete_object(Bucket=self._bucket, Key=key)
        except (ClientError, BotoCoreError) as e:
            raise StorageError(f"storage error: {e}") from e

    async def delete_prefix(self, prefix: str) -> int:
        """Usuwa wszystkie pliki, których klucz zaczyna się od ``prefix``.

        Pliki są usuwane pojedynczo (``DeleteObject``), a nie zbiorczo
        (``DeleteObjects``), bo zbiorcze usuwanie wymaga sum kontrolnych, których
        nie każdy magazyn zgodny z S3 obsługuje. Prefiks powinien kończyć się ``/``,
        żeby np. ``cvs/1`` nie objął też ``cvs/10/...``.

        Returns:
            Liczba usuniętych plików.

        Raises:
            StorageError: Gdy listowanie albo usuwanie się nie powiodło (część plików
                mogła już zostać usunięta; ponowne wywołanie usunie resztę).
        """
        deleted = 0
        request: dict[str, str] = {"Bucket": self._bucket, "Prefix": prefix}
        try:
            while True:
                page = await self._client.list_objects_v2(**request)
                for item in page.get("Contents", []):
                    await self._client.delete_object(Bucket=self._bucket, Key=item["Key"])
                    deleted += 1
                if not page.get("IsTruncated"):
                    return deleted
                request["ContinuationToken"] = page["NextContinuationToken"]
        except (ClientError, BotoCoreError) as e:
            raise StorageError(f"storage error: {e}") from e


@asynccontextmanager
async def open_storage() -> AsyncGenerator[Storage]:
    """Otwiera klienta S3 na czas działania aplikacji i zamyka go przy wyjściu."""
    config = AioConfig(
        connect_timeout=settings.s3_timeout,
        read_timeout=settings.s3_timeout,
        retries={"max_attempts": 2, "mode": "standard"},
        # SeaweedFS (jak MinIO) adresuje buckety w ścieżce, a nie w subdomenie.
        s3={"addressing_style": "path"},
        # Nowsze botocore domyślnie dokładają sumy kontrolne CRC, których nie każdy
        # magazyn zgodny z S3 obsługuje. Wysyłamy je tylko tam, gdzie S3 ich wymaga.
        request_checksum_calculation="when_required",
        response_checksum_validation="when_required",
    )
    session = get_session()
    async with session.create_client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key.get_secret_value(),
        aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
        config=config,
    ) as client:
        yield Storage(client, settings.s3_bucket)
