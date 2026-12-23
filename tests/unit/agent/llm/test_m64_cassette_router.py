"""M6.4: one cassette router for the container's replay and the demo recorder (lead ruling).

Interface fixed here: `agent.llm.router.cassette_router(store, *, mode, model_ids, inners=None,
ledger=None, thinking_off_inner=None) -> ModelRouter`: the router `build_runtime_router` builds
for MODEL_MODE=replay (same `DEFAULT_MAX_TOKENS`, same thinking-off variants), built for either
mode. In record mode `inners[role]` is the role's client, `thinking_off_inner(role)` the client of
the thinking-off variant where it differs from the default (claude-sonnet-5-5 on "reasoning"),
and `ledger` meters every call. `build_runtime_router`'s replay branch is `cassette_router(...,
mode="replay")`. A request recorded through the record router must be HIT by
`build_runtime_router` in replay, for each role and each `thinking_off` value, so a recording made
on the host is what the container replays.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import HumanMessage

from agent.llm.cassette import CassetteMiss, CassetteStore, case_context
from agent.llm.ledger import Ledger
from agent.llm.prices import PriceTable
from agent.llm.router import ROLES, build_runtime_router, cassette_router
from common.config import Settings
from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.llm_api import REPO


def settings() -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
        model_mode="replay",
    )


def fake(label: str, n: int = 4) -> FakeChatModel:
    return FakeChatModel(
        responses=[
            FakeResponse(content=f"{label}-{i}", usage={"input_tokens": 400, "output_tokens": 8})
            for i in range(n)
        ]
    )


@pytest.mark.parametrize("role", list(ROLES))
@pytest.mark.parametrize("thinking_off", [False, True])
def test_a_request_recorded_through_the_record_router_is_hit_in_replay(
    tmp_path: Path, role: str, thinking_off: bool
) -> None:
    cfg = settings()
    model_ids = {"fast": cfg.model_fast, "reasoning": cfg.model_reasoning}
    root = tmp_path / "cassettes"
    ledger = Ledger(
        tmp_path / "ledger.jsonl",
        PriceTable.load(REPO / "evals" / "ledger" / "prices.yaml"),
        phase="M6",
        run_id="run-1",
    )
    record = cassette_router(
        CassetteStore(root),
        mode="record",
        model_ids=model_ids,
        inners={"fast": fake("fast"), "reasoning": fake("reasoning")},
        ledger=ledger,
        thinking_off_inner=lambda r: fake(f"{r}-thinking-off"),
    )
    assert record.model_id("fast") == cfg.model_fast
    assert record.model_id("reasoning") == cfg.model_reasoning
    request = [HumanMessage(content=f"demo request for {role} thinking_off={thinking_off}")]
    with case_context("demo", "demo-1"):
        recorded: Any = record.get(role, thinking_off=thinking_off).invoke(request)  # type: ignore[arg-type]
    assert recorded.content, "the record router answered from its inner model"

    replay = build_runtime_router(cfg, cassette_root=root)
    replayed: Any = replay.get(role, thinking_off=thinking_off).invoke(request)  # type: ignore[arg-type]
    assert replayed.content == recorded.content, "the container's router hits the recording"
    assert (root / cfg.model_fast).exists() or (root / cfg.model_reasoning).exists()


def test_the_other_thinking_form_is_another_request_where_the_model_differs(tmp_path: Path) -> None:
    """For claude-sonnet-5-5 the thinking-off form is part of the key: what the record router
    stored for one form is a miss for the other (the shared router keeps `build_runtime_router`'s
    behaviour). For claude-haiku-5-5 both forms are the same request."""
    cfg = settings()
    root = tmp_path / "cassettes"
    ledger = Ledger(
        tmp_path / "ledger.jsonl",
        PriceTable.load(REPO / "evals" / "ledger" / "prices.yaml"),
        phase="M6",
        run_id="run-1",
    )
    record = cassette_router(
        CassetteStore(root),
        mode="record",
        model_ids={"fast": cfg.model_fast, "reasoning": cfg.model_reasoning},
        inners={"fast": fake("fast"), "reasoning": fake("reasoning")},
        ledger=ledger,
        thinking_off_inner=lambda r: fake(f"{r}-off"),
    )
    request = [HumanMessage(content="one request")]
    with case_context("demo", "demo-1"):
        record.get("reasoning", thinking_off=False).invoke(request)  # type: ignore[arg-type]
        record.get("fast", thinking_off=False).invoke(request)  # type: ignore[arg-type]
    replay = build_runtime_router(cfg, cassette_root=root)
    replay.get("fast", thinking_off=True).invoke(request)  # type: ignore[arg-type]  # same request
    with pytest.raises(CassetteMiss):
        replay.get("reasoning", thinking_off=True).invoke(request)  # type: ignore[arg-type]


def test_replay_mode_needs_no_inner_and_never_calls_one(tmp_path: Path) -> None:
    cfg = settings()
    router = cassette_router(
        CassetteStore(tmp_path / "c"),
        mode="replay",
        model_ids={"fast": cfg.model_fast, "reasoning": cfg.model_reasoning},
    )
    with pytest.raises(CassetteMiss):
        router.get("fast").invoke([HumanMessage(content="nothing recorded")])  # type: ignore[arg-type]


def test_build_runtime_router_replay_is_the_shared_router() -> None:
    import inspect

    from agent.llm import router

    source = inspect.getsource(router.build_runtime_router)
    assert "cassette_router(" in source, "one construction for replay and the recorder"
