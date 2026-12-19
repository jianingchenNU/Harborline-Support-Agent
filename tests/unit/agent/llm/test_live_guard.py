"""The live-model door (M3.7): one module builds a real client, one make target uses it, and
neither CI nor the runtime can reach it (owner decisions budget and D)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from common.config import Settings
from fakes.llm_api import HAIKU, REPO, llm

live: Any = llm("live")
router: Any = llm("router")
cassette: Any = llm("cassette")

SOURCE_ROOTS = ("apps", "packages", "services", "scripts", "evals", "data")
LIVE_MODULE = REPO / "packages" / "agent" / "src" / "agent" / "llm" / "live.py"
EVALS_RUN = REPO / "evals" / "run.py"
SECRET = "sk-ant-api03-SHOULD-NEVER-APPEAR"


def make_settings(**over: Any) -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
        **over,
    )


@pytest.fixture(autouse=True)
def _no_key_in_env(monkeypatch: pytest.MonkeyPatch) -> None:  # pyright: ignore[reportUnusedFunction]
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("MODEL_MODE", raising=False)


def _f(obj: object, name: str) -> Any:
    return getattr(obj, name)


def py_sources() -> list[Path]:
    out: list[Path] = []
    for root in SOURCE_ROOTS:
        base = REPO / root
        if not base.is_dir():
            continue
        out += [
            p
            for p in sorted(base.rglob("*.py"))
            if not {".venv", "node_modules", "__pycache__"} & set(p.parts)
        ]
    return out


def rel(paths: list[Path]) -> list[str]:
    return [str(p.relative_to(REPO)) for p in paths]


# --- behaviour ----------------------------------------------------------------------------


def test_settings_defaults_and_mode_validation() -> None:
    s = make_settings()
    assert _f(s, "anthropic_api_key") is None
    assert _f(s, "model_mode") == "unavailable"
    assert _f(make_settings(model_mode="replay"), "model_mode") == "replay"
    assert _f(make_settings(model_mode="live"), "model_mode") == "live"  # M5.0b: opt-in mode
    with pytest.raises(ValidationError):
        make_settings(model_mode="bogus")


def test_the_api_key_is_a_secret_str() -> None:
    s = make_settings(anthropic_api_key=SECRET)
    assert SECRET not in repr(s)
    assert _f(s, "anthropic_api_key") is not None
    assert _f(s, "anthropic_api_key").get_secret_value() == SECRET


@pytest.mark.parametrize("key", [None, ""])
@pytest.mark.parametrize("role", ["fast", "reasoning"])
def test_build_live_model_without_a_key_says_so_without_a_secret(
    role: str, key: str | None
) -> None:
    s = make_settings(anthropic_api_key=key)
    with pytest.raises(live.LiveKeyMissing) as e:
        live.build_live_model(s, role=role, max_tokens=256)
    assert "ANTHROPIC_API_KEY" in str(e.value)
    assert "sk-ant" not in str(e.value)


PINNED_LANGCHAIN_ANTHROPIC = "1.9.1"


def request_payload(model: Any, text: str = "ping") -> dict[str, Any]:
    """The request body `model` would send, without any network call. It reads the private
    `ChatAnthropic._get_request_payload`; if a library upgrade removes it, fail with what to do."""
    from importlib.metadata import version

    method = getattr(model, "_get_request_payload", None)
    if method is None:
        pytest.fail(
            f"langchain_anthropic {version('langchain-anthropic')} (this test was written "
            f"against {PINNED_LANGCHAIN_ANTHROPIC}) has no `_get_request_payload`: find the "
            "library's new way to inspect the request body offline and update "
            "`request_payload` in this file. The classifier must keep "
            '`thinking: {"type": "disabled"}` and send no sampling parameter.'
        )
    payload: dict[str, Any] = method(text)
    return payload


def test_the_payload_helper_fails_clearly_without_the_private_method() -> None:
    from importlib.metadata import version

    with pytest.raises(pytest.fail.Exception) as info:
        request_payload(object())
    message = str(info.value)
    assert version("langchain-anthropic") in message
    assert PINNED_LANGCHAIN_ANTHROPIC in message
    assert "thinking" in message


def test_the_fast_model_sends_thinking_disabled_and_no_sampling_parameter() -> None:
    """Owner ruling 2026-12-17: classifier thinking off (a short structured-output task, every
    token is billed). The client is only constructed (no request is sent)."""
    from pydantic import SecretStr

    s = make_settings(anthropic_api_key=SecretStr("test-not-a-key"))
    model: Any = live.build_live_model(s, role="fast", max_tokens=1024)
    payload = request_payload(model)
    if "thinking" not in payload:
        pytest.fail(
            "the fast model's request has no `thinking` key: the classifier must send "
            '`thinking: {"type": "disabled"}` (owner ruling 2); payload keys: '
            f"{sorted(payload)}"
        )
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["max_tokens"] == 1024
    assert payload["model"] == _f(s, "model_fast")
    for sampling in ("temperature", "top_p", "top_k"):
        assert sampling not in payload, sampling


def test_unavailable_mode_gives_a_router_that_raises_unavailable(tmp_path: Path) -> None:
    from common.errors import Unavailable

    r = router.build_runtime_router(make_settings(), cassette_root=tmp_path)
    assert isinstance(r, router.UnavailableModelRouter)
    for role in ("fast", "reasoning"):
        with pytest.raises(Unavailable):
            r.get(role)


@pytest.mark.parametrize(
    ("role", "attr"), [("fast", "model_fast"), ("reasoning", "model_reasoning")]
)
def test_replay_mode_gives_replay_only_cassette_models(
    tmp_path: Path, role: str, attr: str
) -> None:
    s = make_settings(model_mode="replay")
    model = router.build_runtime_router(s, cassette_root=tmp_path).get(role)
    assert isinstance(model, cassette.CassetteChatModel)
    from fakes.llm_api import messages

    with cassette.case_context("runtime", "c"), pytest.raises(cassette.CassetteMiss) as e:
        model.invoke(messages())
    assert e.value.model == getattr(s, attr)


def test_replay_router_has_no_live_inner_model(tmp_path: Path) -> None:
    s = make_settings(model_mode="replay", anthropic_api_key=SECRET)  # even with a key present
    model = router.build_runtime_router(s, cassette_root=tmp_path).get("fast")
    assert model.mode == "replay"
    assert model.inner is None
    assert model.model_id == HAIKU


# --- static guards ------------------------------------------------------------------------

CLIENT_IMPORT = re.compile(
    r"^\s*(?:import|from)\s+(?:langchain_anthropic|anthropic)\b|\binit_chat_model\b", re.MULTILINE
)


def test_only_live_py_imports_a_provider_client() -> None:
    offenders = [
        p for p in py_sources() if p != LIVE_MODULE and CLIENT_IMPORT.search(p.read_text())
    ]
    assert rel(offenders) == []


def test_live_module_exists_and_is_the_one_that_imports_the_client() -> None:
    assert LIVE_MODULE.is_file()


def test_build_live_model_is_referenced_only_by_its_module_and_the_eval_runner() -> None:
    offenders = [
        p
        for p in py_sources()
        if p not in (LIVE_MODULE, EVALS_RUN) and "build_live_model" in p.read_text()
    ]
    assert rel(offenders) == []


def test_the_eval_runner_is_the_caller_of_build_live_model() -> None:
    assert "build_live_model" in EVALS_RUN.read_text(encoding="utf-8")


def test_apps_never_reference_the_live_module() -> None:
    pattern = re.compile(
        r"agent\.llm\.live|from\s+agent\.llm\s+import[^\n]*\blive\b|LiveKeyMissing"
    )
    offenders = [
        p
        for p in py_sources()
        if "apps" in p.relative_to(REPO).parts[:1] and pattern.search(p.read_text())
    ]
    assert rel(offenders) == []


def test_the_scanners_would_catch_what_they_guard_against() -> None:
    for line in (
        "import anthropic",
        "from langchain_anthropic import ChatAnthropic",
        "x = init_chat_model('m')",
    ):
        assert CLIENT_IMPORT.search(line), line


def test_no_workflow_can_reach_a_live_model() -> None:
    forbidden = ("test-live", "--record", "ANTHROPIC_API_KEY", "RUN_LIVE", "--live")
    workflows = REPO / ".github" / "workflows"
    offenders = {
        f.name: [w for w in forbidden if w in f.read_text(encoding="utf-8")]
        for f in sorted(workflows.rglob("*"))
        if f.is_file()
    }
    assert {k: v for k, v in offenders.items() if v} == {}


# --- Makefile -----------------------------------------------------------------------------


def make_targets() -> dict[str, tuple[str, str]]:
    """target -> (prerequisite line, recipe text)."""
    text = (REPO / "Makefile").read_text(encoding="utf-8")
    targets: dict[str, tuple[str, str]] = {}
    current: str | None = None
    pre: dict[str, str] = {}
    body: dict[str, list[str]] = {}
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z0-9_.-]+)\s*:(?!=)(.*)$", line)
        if m and not line.startswith("\t"):
            name = str(m.group(1))
            current = name
            pre[name] = m.group(2)
            body.setdefault(name, [])
        elif line.startswith("\t") and current is not None:
            body[current].append(line)
        elif line.strip() == "":
            continue
        else:
            current = None
    for name in pre:
        targets[name] = (pre[name], "\n".join(body[name]))
    return targets


def test_exactly_one_make_target_records_and_it_is_test_live() -> None:
    recording = [t for t, (_, recipe) in make_targets().items() if "--record" in recipe]
    assert recording == ["test-live"]


def test_test_live_requires_a_suite_and_runs_the_eval_runner() -> None:
    _, recipe = make_targets()["test-live"]
    assert "SUITE" in recipe
    assert "evals.run" in recipe
    assert "--suite" in recipe


@pytest.mark.parametrize("target", ["check", "test", "eval"])
def test_default_targets_never_record(target: str) -> None:
    pre, recipe = make_targets()[target]
    assert "--record" not in recipe
    assert "test-live" not in recipe
    assert "test-live" not in pre


def test_eval_replays_and_writes_reports() -> None:
    _, recipe = make_targets()["eval"]
    assert "evals.run" in recipe
    assert "evals/reports" in recipe


def test_nothing_depends_on_test_live() -> None:
    dependents = [
        t
        for t, (pre, _) in make_targets().items()
        if "test-live" in pre.split() and t != "test-live"
    ]
    assert dependents == []
