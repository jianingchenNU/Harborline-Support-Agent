"""Object storage port (raw MIME, attachments) with an in-memory and an S3 implementation.

Keys are content-addressed where the content is the identity (`raw_mime_key`). The S3 client is
aiobotocore, path-style addressing, with the request/response checksums limited to
`when_required`: botocore >= 1.36 otherwise sends CRC checksums that third-party S3 stores may
refuse (plan §2.1).
"""

from __future__ import annotations

from typing import Any, Protocol

from aiobotocore.config import AioConfig  # pyright: ignore[reportMissingTypeStubs]
from aiobotocore.session import (  # pyright: ignore[reportMissingTypeStubs]
    get_session,  # pyright: ignore[reportUnknownVariableType]
)
from botocore.exceptions import ClientError  # pyright: ignore[reportMissingTypeStubs]

from common.config import Settings

_NOT_FOUND = frozenset({"404", "NoSuchKey", "NotFound"})


def raw_mime_key(sha256_hex: str) -> str:
    """Object key of a raw inbound message: `raw/<sha256>.eml`."""
    return f"raw/{sha256_hex}.eml"


class ObjectStore(Protocol):
    async def put(self, key: str, data: bytes, *, content_type: str) -> str:
        """Store `data` under `key` (overwriting) and return its `s3://bucket/key` URI."""
        ...

    async def get(self, key: str) -> bytes: ...

    async def exists(self, key: str) -> bool: ...


class InMemoryObjectStore:
    """Dict-backed store for tests and local runs without MinIO."""

    def __init__(self, bucket: str = "test") -> None:
        self.bucket = bucket
        self.objects: dict[str, bytes] = {}

    async def put(self, key: str, data: bytes, *, content_type: str) -> str:
        self.objects[key] = bytes(data)
        return f"s3://{self.bucket}/{key}"

    async def get(self, key: str) -> bytes:
        return self.objects[key]

    async def exists(self, key: str) -> bool:
        return key in self.objects


class S3ObjectStore:
    """S3-compatible store (MinIO in dev). One short-lived client per call."""

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str | None,
        region: str,
        access_key: str | None,
        secret_key: str | None,
    ) -> None:
        self.bucket = bucket
        self._endpoint_url = endpoint_url
        self._region = region
        self._access_key = access_key
        self._secret_key = secret_key
        self._config = AioConfig(
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> S3ObjectStore:
        access, secret = settings.s3_access_key, settings.s3_secret_key
        return cls(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            region=settings.s3_region,
            access_key=access.get_secret_value() if access else None,
            secret_key=secret.get_secret_value() if secret else None,
        )

    def _client(self) -> Any:
        session: Any = get_session()
        return session.create_client(
            "s3",
            endpoint_url=self._endpoint_url,
            region_name=self._region,
            aws_access_key_id=self._access_key,
            aws_secret_access_key=self._secret_key,
            config=self._config,
        )

    async def put(self, key: str, data: bytes, *, content_type: str) -> str:
        async with self._client() as client:
            await client.put_object(
                Bucket=self.bucket, Key=key, Body=data, ContentType=content_type
            )
        return f"s3://{self.bucket}/{key}"

    async def get(self, key: str) -> bytes:
        async with self._client() as client:
            response = await client.get_object(Bucket=self.bucket, Key=key)
            async with response["Body"] as stream:
                data: bytes = await stream.read()
        return data

    async def exists(self, key: str) -> bool:
        async with self._client() as client:
            try:
                await client.head_object(Bucket=self.bucket, Key=key)
            except ClientError as err:
                response: Any = err.response
                code = str(response.get("Error", {}).get("Code", ""))
                if code in _NOT_FOUND:
                    return False
                raise
        return True

    async def clear(self) -> None:
        """Delete every object of the bucket (the hourly reset of the public demo only)."""
        async with self._client() as client:
            pages = client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket)
            keys = [item["Key"] async for page in pages for item in page.get("Contents", [])]
            for key in keys:
                await client.delete_object(Bucket=self.bucket, Key=key)


__all__ = ["InMemoryObjectStore", "ObjectStore", "S3ObjectStore", "raw_mime_key"]
