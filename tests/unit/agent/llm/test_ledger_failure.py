# ruff: noqa: PT011
"""Ledger `failure` lines (SOP dev tuning 2, agent decision 2026-12-20).

A live request that raises after its reservation (the sonnet gather run: every call answered
`AnthropicInvalidRequestError`) used to leave the reservation open. Decision: the recorder
closes it with a `failure` line; "billing of rejected requests is not stated by Anthropic
(researcher 2026-12-20)", so the reserved amount COUNTS AS SPENT in every cap check.

Interface fixed for the implementer:
- ledger line `{"type": "failure", "id": <reservation id>, "run_id", "phase", "suite",
  "case_id", "model", "at", "cost_micro_usd": <the reserved amount>, "error": <exception TYPE
  name only, never a message>}`; it closes the reservation like a usage line (exactly one
  closing line per reservation; a failure line without a reservation, a second closing line, or
  a non-string `error` is a corrupt file);
- `Ledger.fail(reservation_id, error_type: str) -> int` writes it and returns the cost;
- `run_total`, `phase_total`, `project_total` and the cap checks of `reserve` count usage and
  failure lines (an open reservation still counts at its worst case);
- `CassetteChatModel` in record mode, when the inner call raises after the reservation: calls
  `Ledger.fail(rid, type(err).__name__)`, re-raises the same exception, writes no cassette
  (a later identical call is a miss/record again, not a hit).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from fakes.fake_chat_model import FakeChatModel, FakeModelUnavailable, FakeResponse
from fakes.llm_api import HAIKU, llm, make_ledger, messages

cassette: Any = llm("cassette")
ledger: Any = llm("ledger")

SECRET = "SECRET-MESSAGE-TEXT-9921"
WORST_1000_100 = 150  # 1000*0.10 + 100*0.50 micro-USD, as in test_ledger.py


def rows(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "ledger.jsonl"
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def reserve(lg: Any, case: str = "c1") -> str:
    return lg.reserve(
        model=HAIKU, input_tokens=1000, max_output_tokens=100, suite="sop-dev", case_id=case
    )


# --- the ledger --------------------------------------------------------------------------------
def test_fail_closes_the_reservation_with_its_reserved_cost_and_the_error_type_only(
    tmp_path: Path,
) -> None:
    lg = make_ledger(tmp_path, phase="M5")
    rid = reserve(lg)
    assert lg.fail(rid, "AnthropicInvalidRequestError") == WORST_1000_100
    reservation, failure = rows(tmp_path)
    assert failure["type"] == "failure"
    assert failure["id"] == rid
    for key in ("run_id", "phase", "suite", "case_id", "model"):
        assert failure[key] == reservation[key]
    assert failure["cost_micro_usd"] == reservation["cost_micro_usd"] == WORST_1000_100
    assert failure["error"] == "AnthropicInvalidRequestError"
    assert isinstance(failure["at"], str)


def test_a_reservation_has_exactly_one_closing_line(tmp_path: Path) -> None:
    lg = make_ledger(tmp_path)
    rid = reserve(lg)
    lg.fail(rid, "Boom")
    with pytest.raises(ValueError):
        lg.fail(rid, "Boom")
    with pytest.raises(ValueError):
        lg.settle(rid, ledger.Usage(input_tokens=1, output_tokens=1))
    other = reserve(lg, "c2")
    lg.settle(other, ledger.Usage(input_tokens=1, output_tokens=1))
    with pytest.raises(ValueError):
        lg.fail(other, "Boom")
    with pytest.raises(ValueError):
        lg.fail("no-such-reservation", "Boom")


def test_failure_cost_counts_as_spent_in_run_phase_and_project_totals(tmp_path: Path) -> None:
    lg = make_ledger(tmp_path)
    lg.fail(reserve(lg), "Boom")
    assert (lg.run_total(), lg.phase_total(), lg.project_total()) == (WORST_1000_100,) * 3


@pytest.mark.parametrize(
    ("caps", "reason"),
    [
        ({"run_micro_usd": 2 * WORST_1000_100 - 1}, "run_cap"),
        ({"phase_micro_usd": 2 * WORST_1000_100 - 1}, "phase_cap"),
        ({"project_micro_usd": 2 * WORST_1000_100 - 1}, "project_cap"),
    ],
)
def test_a_failure_line_counts_against_every_cap_of_the_next_reservation(
    tmp_path: Path, caps: dict[str, int], reason: str
) -> None:
    base = {"run_micro_usd": 10**9, "phase_micro_usd": 10**9, "project_micro_usd": 10**9}
    lg = make_ledger(tmp_path, caps=ledger.Caps(**{**base, **caps}))
    lg.fail(reserve(lg), "Boom")  # settled with usage 0 would leave room; a failure does not
    with pytest.raises(ledger.BudgetRefused) as err:
        reserve(lg, "c2")
    assert err.value.reason == reason
    exact = {k: 2 * WORST_1000_100 for k in caps}
    ok = make_ledger(tmp_path / "ok", caps=ledger.Caps(**{**base, **exact}))
    ok.fail(reserve(ok), "Boom")
    reserve(ok, "c2")  # exactly at the cap is allowed


def test_a_corrupt_file_is_refused_for_failure_lines_without_a_reservation_or_a_second_close(
    tmp_path: Path,
) -> None:
    lg = make_ledger(tmp_path)
    rid = reserve(lg)
    lg.fail(rid, "Boom")
    path = tmp_path / "ledger.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text(lines[1] + "\n", encoding="utf-8")  # a failure with no reservation
    with pytest.raises(ValueError):
        lg.run_total()
    path.write_text("\n".join([*lines, lines[1]]) + "\n", encoding="utf-8")  # closed twice
    with pytest.raises(ValueError):
        lg.run_total()
    bad = json.loads(lines[1])
    bad["error"] = 7
    path.write_text("\n".join([lines[0], json.dumps(bad)]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError):
        lg.run_total()


# --- the recorder ------------------------------------------------------------------------------
class Raising(FakeChatModel):
    """An inner client whose request raises (a message that must never reach the ledger)."""

    def _generate(self, *args: Any, **kwargs: Any) -> Any:
        raise FakeModelUnavailable(SECRET)

    async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
        raise FakeModelUnavailable(SECRET)


def record(tmp_path: Path, inner: Any) -> Any:
    store = cassette.CassetteStore(tmp_path / "cassettes")
    return cassette.CassetteChatModel(
        HAIKU, store, mode="record", inner=inner, ledger=make_ledger(tmp_path), max_tokens=256
    )


def test_a_raising_request_writes_one_failure_line_and_the_exception_propagates(
    tmp_path: Path,
) -> None:
    model = record(tmp_path, Raising(responses=[]))
    with cassette.case_context("sop-dev", "sd-01"), pytest.raises(FakeModelUnavailable):
        model.invoke(messages())
    reservation, failure = rows(tmp_path)
    assert reservation["type"] == "reservation"
    assert failure["type"] == "failure"
    assert failure["id"] == reservation["id"]
    assert failure["cost_micro_usd"] == reservation["cost_micro_usd"] > 0
    assert failure["error"] == "FakeModelUnavailable"
    assert SECRET not in (tmp_path / "ledger.jsonl").read_text(encoding="utf-8")
    assert not list((tmp_path / "cassettes").rglob("*.json"))


async def test_the_async_path_closes_the_reservation_too(tmp_path: Path) -> None:
    model = record(tmp_path, Raising(responses=[]))
    with cassette.case_context("sop-dev", "sd-01"), pytest.raises(FakeModelUnavailable):
        await model.ainvoke(messages())
    assert [r["type"] for r in rows(tmp_path)] == ["reservation", "failure"]


def test_a_later_identical_call_is_a_miss_again_and_records_normally(tmp_path: Path) -> None:
    store = cassette.CassetteStore(tmp_path / "cassettes")
    lg = make_ledger(tmp_path)
    failing = cassette.CassetteChatModel(
        HAIKU, store, mode="record", inner=Raising(responses=[]), ledger=lg, max_tokens=256
    )
    with cassette.case_context("sop-dev", "sd-01"), pytest.raises(FakeModelUnavailable):
        failing.invoke(messages())
    replay = cassette.CassetteChatModel(HAIKU, store, mode="replay", inner=None, max_tokens=256)
    with cassette.case_context("sop-dev", "sd-01"), pytest.raises(cassette.CassetteMiss):
        replay.invoke(messages())
    ok = cassette.CassetteChatModel(
        HAIKU,
        store,
        mode="record",
        inner=FakeChatModel(
            responses=[FakeResponse(content="ok", usage={"input_tokens": 500, "output_tokens": 10})]
        ),
        ledger=lg,
        max_tokens=256,
    )
    with cassette.case_context("sop-dev", "sd-01"):
        assert ok.invoke(messages()).content == "ok"
    assert [r["type"] for r in rows(tmp_path)] == [
        "reservation",
        "failure",
        "reservation",
        "usage",
    ]
