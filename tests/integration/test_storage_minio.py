"""S3ObjectStore against the running MinIO (`make up` / `make up-lite`; CI starts MinIO)."""

from __future__ import annotations

import importlib
import uuid
from pathlib import Path

import pytest

from common.config import Settings

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]


async def test_s3_object_store_round_trip() -> None:
    settings = Settings(_env_file=REPO_ROOT / ".env")  # pyright: ignore[reportCallIssue]
    store = importlib.import_module("common.storage").S3ObjectStore.from_settings(settings)
    key = f"test/{uuid.uuid4().hex}.eml"
    payload = b"From: a@nordhavn.example\r\n\r\nbody \xff\x00 bytes\r\n"
    assert await store.exists(key) is False
    uri = await store.put(key, payload, content_type="message/rfc822")
    assert uri == f"s3://{settings.s3_bucket}/{key}"
    assert await store.exists(key) is True
    assert await store.get(key) == payload
