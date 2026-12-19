# ruff: noqa: PT018
"""M5.2a follow-up (containers): api and worker replay recorded model calls.

Owner ruling 2026-12-19: "MODEL_MODE: compose passes it to api and worker (default "replay");
cassettes and the price table are mounted read-only into the worker; a cassette miss is handled
as model_unavailable (human_review), never an error loop and never a live call; no live call
from a container and no writable ledger mounted in M5. RUNTIME_LIVE_MODELS remains false by
default. Add a tasks.md note under M8.1/M9: live runtime in containers (writable ledger,
per-day cap) is decided before the public deployment. Test: with MODEL_MODE=replay and the
mounts described in the compose file, the worker's settings load and a recorded case replays;
with a key present and RUNTIME_LIVE_MODELS off, no request leaves the process (extend it to the
container environment)."

Interface fixed here (the implementer must use exactly these names):
- compose api and worker: `MODEL_MODE: ${MODEL_MODE:-replay}`; worker only: `CASSETTE_DIR` = the
  container path of a read-only bind of `../evals/cassettes`, `PRICE_TABLE_PATH` = the container
  path of a read-only bind of the single file `../evals/ledger/prices.yaml`.
- `common.config.Settings.price_table_path: Path` (env PRICE_TABLE_PATH, default
  evals/ledger/prices.yaml).
- `.env.example` has no active `MODEL_MODE=unavailable` line (a host .env copy would override the
  compose default and silently turn replay off); MODEL_MODE is absent, commented or `replay`.
"""

from __future__ import annotations

import os
import socket
from pathlib import Path
from typing import Any

import pytest

from agent.classify import classify_text
from agent.llm.cassette import CassetteMiss, case_context
from agent.llm.router import build_runtime_router
from common.config import Settings
from fakes.compose_env import COMPOSE_TEXT, REPO, SERVICES, env_of, mounts_of
from fakes.llm_api import messages

PRICES_REL = "../evals/ledger/prices.yaml"
CASSETTES_REL = "../evals/cassettes"
KEY = "sk-ant-test-not-a-real-key"


# ------------------------------------------------------------------ A: compose, static


@pytest.mark.parametrize("service", ["api", "worker"])
def test_api_and_worker_pass_model_mode_defaulting_to_replay(service: str) -> None:
    raw = SERVICES[service]["environment"]["MODEL_MODE"]
    assert raw == "${MODEL_MODE:-replay}"
    assert env_of(service)["MODEL_MODE"] == "replay"


def test_worker_mounts_exactly_the_cassettes_and_the_price_table_read_only() -> None:
    mounts = mounts_of("worker")
    assert sorted(m["source"] for m in mounts) == sorted([CASSETTES_REL, PRICES_REL])
    assert all(m["read_only"] for m in mounts), mounts
    by_source = {m["source"]: m["target"] for m in mounts}
    env = env_of("worker")
    assert env["CASSETTE_DIR"] == by_source[CASSETTES_REL]
    assert env["PRICE_TABLE_PATH"] == by_source[PRICES_REL]
    assert by_source[CASSETTES_REL].startswith("/") and by_source[PRICES_REL].startswith("/")


def test_no_writable_ledger_or_eval_mount_anywhere_and_no_runtime_ledger_path() -> None:
    for name, svc in SERVICES.items():
        for m in mounts_of(name):
            if "ledger" in m["source"] or "cassettes" in m["source"]:
                assert name == "worker", f"{name} mounts {m['source']}"
                assert m["read_only"], f"{name} mounts {m['source']} writable"
                assert not m["source"].endswith("ledger.jsonl")
                assert not m["source"].endswith("ledger"), "never the whole ledger directory"
        env = svc.get("environment") or {}
        assert "RUNTIME_LEDGER_PATH" not in env, name
    assert all(
        "RUNTIME_LEDGER_PATH" not in line.split("#", 1)[0] for line in COMPOSE_TEXT.splitlines()
    )


def test_api_has_no_cassette_or_price_setting_and_commerce_mcp_no_model_setting() -> None:
    api = env_of("api")
    assert "CASSETTE_DIR" not in api and "PRICE_TABLE_PATH" not in api
    mcp = env_of("commerce-mcp")
    for key in ("MODEL_MODE", "CASSETTE_DIR", "PRICE_TABLE_PATH", "MODEL_FAST", "MODEL_REASONING"):
        assert key not in mcp
    assert not any("evals" in m["source"] for m in mounts_of("commerce-mcp"))


@pytest.mark.parametrize("service", ["api", "worker"])
def test_live_models_stay_off_by_default_and_no_key_is_passed(service: str) -> None:
    env = env_of(service)
    assert env["RUNTIME_LIVE_MODELS"] == "false"
    assert not any("ANTHROPIC" in k or k.endswith("API_KEY") for k in env)
    for name in SERVICES:
        assert not any("ANTHROPIC" in k for k in env_of(name)), name
    assert "ANTHROPIC_API_KEY" not in COMPOSE_TEXT  # today's value; keep it so


def test_env_example_does_not_switch_replay_off() -> None:
    lines = [x.strip() for x in (REPO / ".env.example").read_text("utf-8").splitlines()]
    active = [x for x in lines if x.startswith("MODEL_MODE=")]
    assert active in ([], ["MODEL_MODE=replay"]), active


# ------------------------------------------------------------------ B, D: settings from compose


@pytest.fixture
def empty_world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for key in list(os.environ):
        monkeypatch.delenv(key, raising=False)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return tmp_path


def worker_settings(
    monkeypatch: pytest.MonkeyPatch, host: dict[str, str] | None = None, **extra_env: str
) -> Settings:
    """Settings from exactly the worker's compose environment, mount paths mapped to the real
    repository directories (what the read-only binds expose)."""
    env = env_of("worker", host)
    mounts = {m["source"]: m["target"] for m in mounts_of("worker")}
    assert env["CASSETTE_DIR"] == mounts[CASSETTES_REL]
    env["CASSETTE_DIR"] = str(REPO / "evals" / "cassettes")
    env["PRICE_TABLE_PATH"] = str(REPO / "evals" / "ledger" / "prices.yaml")
    for k, v in {**env, **extra_env}.items():
        monkeypatch.setenv(k, v)
    return Settings()  # pyright: ignore[reportCallIssue]


def test_worker_settings_load_with_replay_and_the_mounts(
    empty_world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = worker_settings(monkeypatch)
    assert s.model_mode == "replay"
    assert s.cassette_dir == REPO / "evals" / "cassettes"
    assert s.price_table_path == REPO / "evals" / "ledger" / "prices.yaml"  # pyright: ignore[reportAttributeAccessIssue]
    assert s.runtime_live_models is False
    assert s.runtime_ledger_path is None
    assert s.anthropic_api_key is None


async def test_a_recorded_case_replays_through_the_worker_router(
    empty_world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evals.suites import classifier_input

    s = worker_settings(monkeypatch)
    router = build_runtime_router(s, cassette_root=s.cassette_dir)
    # bitext-dev bx-0002 is committed under evals/cassettes (the M3.9 replay gate).
    with case_context("bitext-dev", "bx-0002"):
        result = await classify_text(
            router.get("fast"), classifier_input("", "cancel purchase {{Order Number}}")
        )
    assert result.primary.intent.value == "order_cancellation"


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    attempts: list[str] = []

    def boom(*_a: Any, **_k: Any) -> Any:
        attempts.append("network")
        raise AssertionError("a network request was attempted")

    import httpx

    monkeypatch.setattr(socket.socket, "connect", boom)
    monkeypatch.setattr(socket.socket, "connect_ex", boom)
    monkeypatch.setattr(httpx.Client, "send", boom)
    monkeypatch.setattr(httpx.AsyncClient, "send", boom)
    import agent.llm.live as live_mod

    def no_client(*_a: Any, **_k: Any) -> Any:
        attempts.append("provider client built")
        raise AssertionError("a provider client was built")

    monkeypatch.setattr(live_mod, "build_live_model", no_client)
    return attempts


@pytest.mark.parametrize("role", ["fast", "reasoning"])
async def test_key_present_and_live_off_in_the_container_env_sends_nothing(
    role: str, empty_world: Path, monkeypatch: pytest.MonkeyPatch, no_network: list[str]
) -> None:
    s = worker_settings(monkeypatch, ANTHROPIC_API_KEY=KEY)
    assert s.anthropic_api_key is not None and s.runtime_live_models is False
    assert s.model_mode == "replay"
    router = build_runtime_router(s, cassette_root=s.cassette_dir)
    with case_context("runtime", "never-recorded"), pytest.raises(CassetteMiss):
        await router.get(role).ainvoke(messages())  # type: ignore[arg-type]
    assert no_network == []


@pytest.mark.parametrize(
    "host",
    [
        {"MODEL_MODE": "live"},
        {"MODEL_MODE": "live", "RUNTIME_LIVE_MODELS": "true"},  # still no ledger path
    ],
)
def test_live_mode_from_the_container_env_refuses_to_start(
    host: dict[str, str],
    empty_world: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_network: list[str],
) -> None:
    s = worker_settings(monkeypatch, host, ANTHROPIC_API_KEY=KEY)
    assert s.model_mode == "live"
    with pytest.raises(RuntimeError):
        build_runtime_router(s, cassette_root=s.cassette_dir)
    assert no_network == []


# ------------------------------------------------------------------ G: tasks.md notes


def _tasks() -> list[str]:
    return (REPO / "specs" / "001-support-agent" / "tasks.md").read_text("utf-8").splitlines()


def _section(prefix: str) -> str:
    lines = _tasks()
    start = next(i for i, x in enumerate(lines) if x.startswith(prefix))
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return "\n".join(lines[start:end])


def test_tasks_md_notes_live_runtime_in_containers_is_decided_before_deployment() -> None:
    text = _section("## M8") + _section("## M9")
    assert "live runtime in containers" in text.lower()
    assert "writable ledger" in text.lower() and "per-day" in text.lower()


def test_tasks_md_notes_production_secrets_replace_the_dev_uid_approach() -> None:
    text = _section("## M9").lower()
    assert "host uid" in text or "dev uid" in text
    assert "production secrets" in text
