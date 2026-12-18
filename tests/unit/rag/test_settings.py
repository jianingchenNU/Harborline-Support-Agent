"""common.config.Settings: the TEI endpoints and model names added in M4.2b."""

from __future__ import annotations

import pytest

from common.config import Settings, get_settings

REQUIRED = {
    "DATABASE_URL": "postgresql+asyncpg://u:p@localhost/db",
    "VALKEY_URL": "redis://localhost:6379/1",
}
OPTIONAL = ["TEI_EMBED_URL", "TEI_RERANK_URL", "EMBEDDING_MODEL", "RERANK_MODEL"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in OPTIONAL:
        monkeypatch.delenv(k, raising=False)
    for k, v in REQUIRED.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()


def field(s: Settings, name: str) -> object:
    return getattr(s, name)  # fields added in M4.2b


def make() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


def test_defaults() -> None:
    s = make()
    assert field(s, "tei_embed_url") is None
    assert field(s, "tei_rerank_url") is None
    assert field(s, "embedding_model") == "BAAI/bge-m3"
    assert field(s, "rerank_model") == "BAAI/bge-reranker-v2-m3"


def test_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEI_EMBED_URL", "http://127.0.0.1:18080")
    monkeypatch.setenv("TEI_RERANK_URL", "http://127.0.0.1:18081")
    monkeypatch.setenv("EMBEDDING_MODEL", "other/embedder")
    monkeypatch.setenv("RERANK_MODEL", "other/reranker")
    s = make()
    assert field(s, "tei_embed_url") == "http://127.0.0.1:18080"
    assert field(s, "tei_rerank_url") == "http://127.0.0.1:18081"
    assert field(s, "embedding_model") == "other/embedder"
    assert field(s, "rerank_model") == "other/reranker"
