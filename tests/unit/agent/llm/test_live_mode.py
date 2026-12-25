"""M8.1 live mode (owner 2026-12-24): the money per day and per ticket, the tools of the metered
model, the running demo clock, and where the key may go. The model is a fake."""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda

from agent.drafting.text_check import JOB, answer_check, job_guard
from agent.llm.failures import failure_reason
from agent.llm.ledger import (
    BudgetRefused,
    Caps,
    Ledger,
    Usage,
    day_total,
    live_caps,
)
from agent.llm.metered import MeteredChatModel, calls_for_ticket
from agent.llm.prices import PriceTable
from agent.llm.router import LIVE_MAX_TOKENS
from api import live_demo
from common.clock import FixedClockRefused, resolve_clock
from common.config import Settings
from common.time import utcnow
from fakes.llm_api import REPO
from worker import main as worker_main

SONNET = "claude-sonnet-5-5"
NOON = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
PRICES = PriceTable.load(REPO / "evals" / "ledger" / "prices.yaml")
LIVE_FILE = REPO / "infra" / "compose.live.yml"
KEY = "ANTHROPIC_API_KEY"


def live_ledger(path: Path, now: datetime = NOON, *, ticket: int = 500_000) -> Ledger:
    return Ledger(
        path, PRICES, phase="M8", run_id=uuid.uuid4().hex, caps=live_caps(ticket), clock=lambda: now
    )


def spend(ledger: Ledger, output_tokens: int, case: str = "-") -> None:
    rid = ledger.reserve(
        model=SONNET, input_tokens=1, max_output_tokens=1, suite="runtime", case_id=case
    )
    ledger.settle(rid, Usage(input_tokens=0, output_tokens=output_tokens))


def test_the_limit_of_the_day_holds_across_restarts_and_ends_with_the_utc_day(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ledger.jsonl"
    one = PRICES.cost_micro_usd(SONNET, input_tokens=0, output_tokens=1000)
    spend(live_ledger(path), 490_000 * 1000 // one)
    assert 480_000 < day_total(path, NOON) <= 490_000

    again = live_ledger(path)  # a new process: only the file is left
    with pytest.raises(BudgetRefused) as refused:
        again.reserve(
            model=SONNET, input_tokens=5_000, max_output_tokens=1_500, suite="runtime", case_id="-"
        )
    assert refused.value.reason == "day_cap"
    assert failure_reason(refused.value) == "budget_exceeded"

    tomorrow = NOON + timedelta(hours=12)
    assert day_total(path, tomorrow) == 0
    spend(live_ledger(path, tomorrow), 1)


def test_one_ticket_has_its_own_limit(tmp_path: Path) -> None:
    ledger = live_ledger(tmp_path / "ledger.jsonl", ticket=20_000)
    one = PRICES.cost_micro_usd(SONNET, input_tokens=0, output_tokens=1000)
    spend(ledger, 20_000 * 1000 // one, case="t-1")
    with pytest.raises(BudgetRefused, match="case_cap"):
        spend(ledger, 1, case="t-1")
    spend(ledger, 1, case="t-2")


def test_an_unreadable_cost_file_stops_the_calls(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    path.write_text("not a ledger\n")
    with pytest.raises(ValueError, match="corrupt"):
        spend(live_ledger(path), 1)


class ToolModel(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "tools"

    def _generate(self, messages: Any, *a: Any, **k: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=""))])

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
        call = {"name": "get_order", "args": {"ref": "FI-1007"}, "id": "c1"}
        return RunnableLambda(
            lambda _: AIMessage(content="", tool_calls=[call], usage_metadata=usage)  # pyright: ignore[reportArgumentType]
        )


async def test_the_metered_model_offers_tools_and_books_the_call_on_the_ticket(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ledger.jsonl"
    model = MeteredChatModel(SONNET, ToolModel(), live_ledger(path))
    tool = {
        "type": "function",
        "function": {"name": "get_order", "description": "An order", "parameters": {}},
    }
    with calls_for_ticket("t-9"):
        answer = await model.bind_tools([tool], tool_choice="auto").ainvoke([HumanMessage("hi")])
    assert answer.tool_calls[0]["name"] == "get_order"
    reservation, usage = [json.loads(x) for x in path.read_text().splitlines()]
    assert (reservation["case_id"], usage["type"], usage["output_tokens"]) == ("t-9", "usage", 5)
    assert reservation["input_tokens"] > len("get_order") + len("An order")


# --- the check of a person's text through the worker ----------------------------------------------
class Valkey:
    """The few commands `text_check` uses; a job runs at once, as if the worker were idle."""

    def __init__(self, worker: Any = None) -> None:
        self.values: dict[str, Any] = {}
        self.jobs: list[tuple[Any, ...]] = []
        self.worker = worker

    async def set(self, name: str, value: str, *, ex: int) -> None:
        self.values[name] = value

    async def getdel(self, name: str) -> Any:
        return self.values.pop(name, None)

    async def rpush(self, name: str, *values: str) -> int:
        self.values[name] = list(values)
        return len(values)

    async def expire(self, name: str, time: int) -> bool:
        return True

    async def blpop(self, keys: list[str], timeout: float) -> Any:  # noqa: ASYNC109
        found = self.values.pop(keys[0], None)
        return None if found is None else (keys[0], found[0])

    async def enqueue_job(self, function: str, *args: Any, **kwargs: Any) -> None:
        self.jobs.append((function, *args))
        if self.worker is not None:
            await answer_check(self, args[0], self.worker)


async def test_the_worker_checks_a_text_and_the_queue_never_carries_it() -> None:
    advice = [{"check": "tone", "detail": "too short"}]
    seen: list[Any] = []

    async def model_check(text: str, **kwargs: Any) -> list[dict[str, str]]:
        seen.append((text, kwargs["ticket_id"]))
        return advice

    valkey = Valkey(model_check)

    async def store() -> Valkey:
        return valkey

    ticket = uuid.uuid4()
    guard = job_guard(store, wait_s=0.1)
    assert await guard("My text", ticket_id=ticket, message_id=ticket) == advice
    assert seen == [("My text", ticket)]
    ((job, check_id),) = valkey.jobs
    assert job == JOB == worker_main.check_reply_text.__name__
    assert uuid.UUID(check_id)

    valkey.worker = None  # no worker: "not checked" after the wait
    with pytest.raises(Exception, match="no answer from the worker"):
        await guard("My text", ticket_id=ticket, message_id=ticket)


# --- the clock and the start ----------------------------------------------------------------------
def settings(**over: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": "postgresql+asyncpg://u:p@h/harborline_demo",
        "valkey_url": "redis://h:6379/2",
        "model_mode": "live",
        "erp_adapter": "fake",
        **over,
    }
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def test_the_demo_clock_runs_and_only_in_the_live_demo(monkeypatch: pytest.MonkeyPatch) -> None:
    demo = {"model_mode": "live", "erp_adapter": "fake", "database": "harborline_demo"}
    clock = resolve_clock(None, offset_seconds=-1000, **demo)  # type: ignore[arg-type]
    assert abs((utcnow() - clock()).total_seconds() - 1000) < 5
    for wrong in ({"model_mode": "replay"}, {"erp_adapter": "odoo"}, {"database": "harborline"}):
        with pytest.raises(FixedClockRefused):
            resolve_clock(None, offset_seconds=-1000, **{**demo, **wrong})  # type: ignore[arg-type]
    with pytest.raises(FixedClockRefused):  # a standing clock stays refused with live models
        resolve_clock(NOON, model_mode="live", erp_adapter="fake")
    monkeypatch.setenv("HARBORLINE_CLOCK_OFFSET_SECONDS", "-1000")
    assert settings().demo_clock
    with pytest.raises(ValueError, match="HARBORLINE_CLOCK_OFFSET_SECONDS"):
        settings(model_mode="replay")


@pytest.mark.parametrize(
    "wrong",
    [{"erp_adapter": "odoo"}, {"database_url": "postgresql+asyncpg://u:p@h/harborline"}],
    ids=["odoo", "dev-database"],
)
async def test_a_live_worker_starts_only_on_the_demo(wrong: dict[str, Any]) -> None:
    ready = settings(checkpoint_database_url="postgresql://u:p@h/x", **wrong)
    with pytest.raises(RuntimeError, match="MODEL_MODE=live is allowed only"):
        await worker_main.start({}, ready)


# --- where the key may go -------------------------------------------------------------------------
def test_only_the_worker_of_the_live_file_gets_the_key() -> None:
    services: dict[str, Any] = yaml.safe_load(LIVE_FILE.read_text())["services"]
    holders = {name for name, s in services.items() if KEY in json.dumps(s)}
    assert holders == {"worker"}
    assert services["worker"]["restart"] == "no"
    assert "env_file" not in LIVE_FILE.read_text()
    assert "ports" not in LIVE_FILE.read_text()
    others = [*(REPO / "infra").rglob("*.yml"), *(REPO / ".github").rglob("*.yml")]
    word_only = f"${{{KEY}:+yes}}"  # compose puts in "yes" or nothing, never the key
    text_of = {p.name: p.read_text().replace(word_only, "") for p in others}
    assert [name for name, text in text_of.items() if KEY in text] == [LIVE_FILE.name]


def test_only_make_demo_live_uses_the_live_file() -> None:
    makefile = (REPO / "Makefile").read_text()
    recipes = re.split(r"^(?=[a-zA-Z_-]+:)", makefile, flags=re.MULTILINE)
    users = [r.partition(":")[0] for r in recipes if re.search(r"^\t.*compose\.live", r, re.M)]
    assert users == ["demo-live"]
    commands = [x for x in makefile.splitlines() if x.startswith("\t")]
    assert not [x for x in commands if KEY in x]


def test_a_live_call_may_have_30000_input_tokens_and_a_recording_20000(tmp_path: Path) -> None:
    assert (live_caps(1).input_tokens, Caps().input_tokens) == (30_000, 20_000)
    ledger = live_ledger(tmp_path / "ledger.jsonl", NOON)
    ledger.reserve(model=SONNET, input_tokens=30_000, max_output_tokens=1, suite="s", case_id="c")
    with pytest.raises(BudgetRefused, match="30001 input tokens"):
        ledger.reserve(
            model=SONNET, input_tokens=30_001, max_output_tokens=1, suite="s", case_id="c"
        )


def test_the_console_says_used_up_before_the_largest_call_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    largest = PRICES.cost_micro_usd(
        SONNET, input_tokens=live_caps(1).input_tokens, output_tokens=LIVE_MAX_TOKENS
    )
    assert largest == live_demo.ONE_CALL_MICRO_USD
    status = live_demo.live_status(path, NOON)
    assert (status.on, status.used_up) == (True, False)
    path.write_text("not a ledger\n")
    unreadable = live_demo.live_status(path, NOON)
    assert (unreadable.spent, unreadable.used_up) == (None, True)
    assert not live_demo.live_status(None, NOON).on
