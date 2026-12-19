"""M5.0b: runtime live model calls are opt-in (RUNTIME_LIVE_MODELS, default off) and accounted.

Interface assumed (the implementer may rename nothing here without telling the test author):
- `common.config.Settings.runtime_live_models: bool = False`, `Settings.runtime_ledger_path:
  Path | None = None` (no default: live mode refuses to start without it) and
  `Settings.model_mode` accepting `"live"`.
- `agent.llm.ledger.CURRENT_PHASE` (a member of KNOWN_PHASES): the phase of runtime reservations.
- `build_runtime_router(settings, *, cassette_root, inner_factory=None, caps=None, prices=None)`:
  in live mode every model is wrapped so that each call reserves in the ledger at
  `settings.runtime_ledger_path` (suite `runtime`) before the inner call and settles after it.
  `inner_factory(role) -> BaseChatModel` defaults to `agent.llm.live.build_live_model`.
- A refused reservation raises `agent.llm.ledger.BudgetRefused` out of `invoke`/`ainvoke`.
"""

from __future__ import annotations

import json
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from common.config import Settings
from common.errors import Unavailable
from fakes.llm_api import REPO, llm, messages

router: Any = llm("router")
ledger_mod: Any = llm("ledger")
cassette: Any = llm("cassette")
prices_mod: Any = llm("prices")

KEY = "sk-ant-test-not-a-real-key"
COMMITTED_PRICES = REPO / "evals" / "ledger" / "prices.yaml"


def make_settings(**over: Any) -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
        **over,
    )


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:  # pyright: ignore[reportUnusedFunction]
    for name in ("ANTHROPIC_API_KEY", "MODEL_MODE", "RUNTIME_LIVE_MODELS", "RUNTIME_LEDGER_PATH"):
        monkeypatch.delenv(name, raising=False)


class CountingModel(BaseChatModel):
    """A fake inner model: counts calls, returns a fixed answer with usage metadata."""

    calls: list[int] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "counting"

    def _generate(
        self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kw: Any
    ) -> ChatResult:
        self.calls.append(1)
        msg = AIMessage(
            content="ok",
            usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        )
        return ChatResult(generations=[ChatGeneration(message=msg)])


def factory_for(models: dict[str, CountingModel]) -> Callable[[str], BaseChatModel]:
    return lambda role: models[role]


def ledger_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def live_settings(tmp_path: Path, **over: Any) -> Settings:
    return make_settings(
        model_mode="live",
        runtime_live_models=True,
        runtime_ledger_path=tmp_path / "runtime-ledger.jsonl",
        **over,
    )


def prices() -> Any:
    return prices_mod.PriceTable.load(COMMITTED_PRICES)


# --- 1. settings --------------------------------------------------------------------------


def test_runtime_live_models_defaults_to_false() -> None:
    s = make_settings()
    assert s.runtime_live_models is False  # pyright: ignore[reportAttributeAccessIssue]
    assert s.runtime_ledger_path is None  # pyright: ignore[reportAttributeAccessIssue]


@pytest.mark.parametrize(("raw", "want"), [("true", True), ("false", False), ("1", True)])
def test_runtime_live_models_parses_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, raw: str, want: bool
) -> None:
    monkeypatch.setenv("RUNTIME_LIVE_MODELS", raw)
    assert make_settings().runtime_live_models is want  # pyright: ignore[reportAttributeAccessIssue]


def test_model_mode_accepts_live() -> None:
    assert make_settings(model_mode="live").model_mode == "live"


# --- 2. key present, setting off: no request leaves the process ---------------------------


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    attempts: list[str] = []

    def boom(*a: Any, **k: Any) -> Any:
        attempts.append("network")
        raise AssertionError("a network request was attempted")

    import httpx

    monkeypatch.setattr(socket.socket, "connect", boom)
    monkeypatch.setattr(socket.socket, "connect_ex", boom)
    monkeypatch.setattr(httpx.Client, "send", boom)
    monkeypatch.setattr(httpx.AsyncClient, "send", boom)
    import agent.llm.live as live_mod

    def no_client(*a: Any, **k: Any) -> Any:
        attempts.append("provider client built")
        raise AssertionError("a provider client was built")

    monkeypatch.setattr(live_mod, "build_live_model", no_client)
    return attempts


@pytest.mark.parametrize("mode", ["unavailable", "replay"])
@pytest.mark.parametrize("role", ["fast", "reasoning"])
def test_key_present_and_setting_off_sends_nothing(
    tmp_path: Path, no_network: list[str], mode: str, role: str
) -> None:
    s = make_settings(model_mode=mode, anthropic_api_key=KEY)
    assert s.runtime_live_models is False  # pyright: ignore[reportAttributeAccessIssue]
    expected: type[Exception] = Unavailable if mode == "unavailable" else cassette.CassetteMiss
    r = router.build_runtime_router(s, cassette_root=tmp_path)
    with cassette.case_context("runtime", "c"), pytest.raises(expected):
        r.get(role).invoke(messages())
    assert no_network == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["unavailable", "replay"])
async def test_key_present_and_setting_off_sends_nothing_async(
    tmp_path: Path, no_network: list[str], mode: str
) -> None:
    s = make_settings(model_mode=mode, anthropic_api_key=KEY)
    expected: type[Exception] = Unavailable if mode == "unavailable" else cassette.CassetteMiss
    r = router.build_runtime_router(s, cassette_root=tmp_path)
    with cassette.case_context("runtime", "c"), pytest.raises(expected):
        await r.get("fast").ainvoke(messages())
    assert no_network == []


# --- 3 and 4. live mode refusals ----------------------------------------------------------


def test_live_mode_with_the_setting_off_refuses_to_start(tmp_path: Path) -> None:
    s = make_settings(
        model_mode="live",
        anthropic_api_key=KEY,
        runtime_ledger_path=tmp_path / "l.jsonl",
    )
    with pytest.raises(RuntimeError, match="RUNTIME_LIVE_MODELS"):
        router.build_runtime_router(s, cassette_root=tmp_path)
    assert not (tmp_path / "l.jsonl").exists()


def test_live_mode_without_a_runtime_ledger_path_refuses_to_start(tmp_path: Path) -> None:
    s = make_settings(model_mode="live", runtime_live_models=True, anthropic_api_key=KEY)
    with pytest.raises(RuntimeError, match="RUNTIME_LEDGER_PATH"):
        router.build_runtime_router(s, cassette_root=tmp_path, inner_factory=lambda role: None)


def test_the_runtime_ledger_is_not_the_committed_eval_ledger(tmp_path: Path) -> None:
    committed = REPO / "evals" / "ledger" / "ledger.jsonl"
    s = make_settings(
        model_mode="live",
        runtime_live_models=True,
        anthropic_api_key=KEY,
        runtime_ledger_path=committed,
    )
    with pytest.raises(RuntimeError, match="ledger"):
        router.build_runtime_router(s, cassette_root=tmp_path, inner_factory=lambda role: None)


def test_the_setting_on_without_live_mode_stays_offline(
    tmp_path: Path, no_network: list[str]
) -> None:
    s = make_settings(runtime_live_models=True, anthropic_api_key=KEY)  # MODEL_MODE unavailable
    r = router.build_runtime_router(s, cassette_root=tmp_path)
    with pytest.raises(Unavailable):
        r.get("fast").invoke(messages())
    assert no_network == []


# --- 5. live mode goes through the ledger -------------------------------------------------


def test_each_call_writes_a_reservation_then_a_usage_line_under_suite_runtime(
    tmp_path: Path,
) -> None:
    s = live_settings(tmp_path)
    inner = {"fast": CountingModel(), "reasoning": CountingModel()}
    r = router.build_runtime_router(
        s, cassette_root=tmp_path, inner_factory=factory_for(inner), prices=prices()
    )
    out = r.get("fast").invoke(messages())
    assert out.content == "ok"
    assert len(inner["fast"].calls) == 1
    rows = ledger_rows(tmp_path / "runtime-ledger.jsonl")
    assert [x["type"] for x in rows] == ["reservation", "usage"]
    assert rows[0]["id"] == rows[1]["id"]
    for row in rows:
        assert row["suite"] == "runtime"
        assert row["model"] == s.model_fast
        assert row["phase"] == ledger_mod.CURRENT_PHASE
    assert ledger_mod.CURRENT_PHASE in ledger_mod.KNOWN_PHASES
    assert rows[1]["input_tokens"] == 10
    assert rows[1]["output_tokens"] == 5


@pytest.mark.asyncio
async def test_async_calls_are_accounted_too(tmp_path: Path) -> None:
    inner = {"fast": CountingModel(), "reasoning": CountingModel()}
    r = router.build_runtime_router(
        live_settings(tmp_path),
        cassette_root=tmp_path,
        inner_factory=factory_for(inner),
        prices=prices(),
    )
    await r.get("reasoning").ainvoke(messages())
    rows = ledger_rows(tmp_path / "runtime-ledger.jsonl")
    assert [x["type"] for x in rows] == ["reservation", "usage"]
    assert rows[0]["model"] == "claude-sonnet-5-5"


def test_a_model_missing_from_the_price_table_is_refused_before_any_inner_call(
    tmp_path: Path,
) -> None:
    s = live_settings(tmp_path, model_fast="not-a-priced-model")
    inner = {"fast": CountingModel(), "reasoning": CountingModel()}

    def build_and_call() -> None:  # refused at build or at the call, never reaching inner
        r = router.build_runtime_router(
            s, cassette_root=tmp_path, inner_factory=factory_for(inner), prices=prices()
        )
        r.get("fast").invoke(messages())

    with pytest.raises(ledger_mod.BudgetRefused) as e:
        build_and_call()
    assert getattr(e.value, "reason", None) == "unknown_model" or "price" in str(e.value)
    assert inner["fast"].calls == []
    assert [x for x in ledger_rows(tmp_path / "runtime-ledger.jsonl") if x["type"] == "usage"] == []


@pytest.mark.parametrize(
    ("caps", "reason"),
    [
        (
            lambda: ledger_mod.Caps(phase_micro_usd={"M3": 1, "M4": 1, "M5": 1, "M6": 1, "M8": 1}),
            "phase_cap",
        ),
        (lambda: ledger_mod.Caps(project_micro_usd=1), "project_cap"),
        (lambda: ledger_mod.Caps(run_micro_usd=1), "run_cap"),
    ],
)
def test_a_cap_refusal_stops_the_call(tmp_path: Path, caps: Callable[[], Any], reason: str) -> None:
    inner = {"fast": CountingModel(), "reasoning": CountingModel()}
    r = router.build_runtime_router(
        live_settings(tmp_path),
        cassette_root=tmp_path,
        inner_factory=factory_for(inner),
        prices=prices(),
        caps=caps(),
    )
    with pytest.raises(ledger_mod.BudgetRefused) as e:
        r.get("fast").invoke(messages())
    assert e.value.reason == reason
    assert inner["fast"].calls == []
    assert ledger_rows(tmp_path / "runtime-ledger.jsonl") == []


def test_live_mode_binds_no_recording_cassette(tmp_path: Path) -> None:
    inner = {"fast": CountingModel(), "reasoning": CountingModel()}
    r = router.build_runtime_router(
        live_settings(tmp_path),
        cassette_root=tmp_path / "cassettes",
        inner_factory=factory_for(inner),
        prices=prices(),
    )
    r.get("fast").invoke(messages())
    assert not (tmp_path / "cassettes").exists()


# --- 6. static: compose and .env.example --------------------------------------------------


def test_compose_worker_and_api_declare_runtime_live_models_false() -> None:
    doc = yaml.safe_load((REPO / "infra" / "compose.dev.yml").read_text(encoding="utf-8"))
    for service in ("api", "worker"):
        env = doc["services"][service]["environment"]
        assert "RUNTIME_LIVE_MODELS" in env, service
        assert str(env["RUNTIME_LIVE_MODELS"]).strip().lower() in {
            "false",
            "${runtime_live_models:-false}",
        }, service


def test_compose_never_passes_the_api_key_or_live_mode_by_default() -> None:
    text = (REPO / "infra" / "compose.dev.yml").read_text(encoding="utf-8")
    assert "ANTHROPIC_API_KEY" not in text
    assert "MODEL_MODE: live" not in text


def test_env_example_declares_runtime_live_models_false() -> None:
    lines = (REPO / ".env.example").read_text(encoding="utf-8").splitlines()
    assert "RUNTIME_LIVE_MODELS=false" in [x.strip() for x in lines]
    assert "MODEL_MODE=live" not in [x.strip() for x in lines]
