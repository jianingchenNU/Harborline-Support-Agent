# ruff: noqa: PT018
"""common.storage: the ObjectStore port and its in-memory implementation (M3.1)."""

from __future__ import annotations

import hashlib
import importlib
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st


def _storage() -> Any:
    return importlib.import_module("common.storage")


def test_raw_mime_key_is_content_addressed() -> None:
    digest = hashlib.sha256(b"abc").hexdigest()
    assert _storage().raw_mime_key(digest) == f"raw/{digest}.eml"


async def test_put_get_exists_round_trip() -> None:
    store = _storage().InMemoryObjectStore("my-bucket")
    assert await store.exists("raw/a.eml") is False
    uri = await store.put("raw/a.eml", b"data", content_type="message/rfc822")
    assert uri == "s3://my-bucket/raw/a.eml"
    assert await store.exists("raw/a.eml") is True
    assert await store.get("raw/a.eml") == b"data"
    assert store.objects == {"raw/a.eml": b"data"}


async def test_default_bucket_is_test() -> None:
    uri = await _storage().InMemoryObjectStore().put("k", b"", content_type="text/plain")
    assert uri == "s3://test/k"


async def test_put_overwrites_the_same_key() -> None:
    store = _storage().InMemoryObjectStore()
    await store.put("k", b"one", content_type="text/plain")
    await store.put("k", b"two", content_type="text/plain")
    assert await store.get("k") == b"two"


async def test_get_of_a_missing_key_raises() -> None:
    store = _storage().InMemoryObjectStore()
    with pytest.raises(Exception):  # noqa: B017, PT011 - the exception type is not specified
        await store.get("missing")


@given(st.binary(max_size=2048))
def test_raw_key_for_any_content_is_stable_and_safe(data: bytes) -> None:
    digest = hashlib.sha256(data).hexdigest()
    key = _storage().raw_mime_key(digest)
    assert key == f"raw/{digest}.eml"
    assert key.count("/") == 1 and ".." not in key
