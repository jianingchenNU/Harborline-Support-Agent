# ruff: noqa: PT018, E501
"""M6.4: the demo cassettes are recorded on the host through the worker's own wiring against the
demo stack, and replayed in the containers (lead ruling).

THE INTERFACE THESE TESTS FIX for the implementer:

`evals.run`: a `demo` suite, `SUITES["demo"]` (name "demo"), named-only (`NAMED_ONLY_SUITES`),
a reasoning suite (`REASONING_SUITES`: it asks both models), recorded under
`BATCH_CAP_MICRO_USD`, never in `make eval`. `make test-live SUITE=demo` records it; `test-live`
stays the only `--record` target.

`evals.demo.record` (new):
- `demo_clock(path=CASES_PATH) -> datetime`: the aware-UTC "clock" of `evals/demo/cases.json`;
  equal to the `HARBORLINE_FIXED_NOW` of the `make demo` recipe.
- `case_id_of(message_id) -> str`: "<demo-2@host>" -> "demo-2" (a Message-ID without a demo-N
  local part is a `ValueError`).
- `async run_cases(cases, run_job)`: for each case in order, `await run_job(case)` inside
  `case_context("demo", <its id>)`.
- `fingerprint(results) -> str`: sha256 hex of the canonical JSON of the typed tool results the
  run saw (a sequence of mappings): independent of key order, dependent on every value and on
  the order of the sequence's entries as sorted by (tool, canonical arguments).
- `write_recorded(path, *, fingerprint, clock, case_ids)` writes `evals/demo/recorded.json`
  with exactly the keys `fingerprint`, `clock` (ISO, Z), `case_ids`, `suite` ("demo").
- `Probes` (Protocol): `worker_alive() -> bool` (another worker consuming the queue),
  `fx_as_of() -> date` (commerce-mcp `get_fx_rate` as_of), `claims_for_order(so_no) -> int`.
- `refusals(settings, *, model_ids, probes, cases=None) -> list[str]`: the reasons a recording
  must not start (empty = go). Never contains a secret.
- `main(argv=None, *, settings=None, probes=None, runner=None, recorded_path=None, out=print)
  -> int`: `--record` (needs the key; else replay), `--report PATH` accepted. Refusals: print
  each, return a non-zero code (2), call no runner. Without `--record` it replays on the host
  (the same preflight) and reports misses per case. `runner(cases, *, record, clock) ->
  RunResult(misses: dict[case_id, list[str]], tool_results: list[dict])` is the injected seam
  that drives the in-process arq worker; on a recording `main` writes `recorded.json`.

`evals.demo.driver` (extended): `check_recorded(path, current_fingerprint) -> list[str]`;
`main` calls it (static check) before posting; `outcome_lines` of a case whose ticket is held
with `model_unavailable` ends with "cassette miss in replay: re-record with make test-live
SUITE=demo".

`make demo` recreates commerce-mcp (a fresh fake ERP) before the driver.
"""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agent.llm.cassette import current_case
from common.config import Settings
from fakes.m64_env import (
    EVALS,
    MAKEFILE,
    REPO,
    demo_cases,
    evals_module,
    expand,
    makefile_recipes,
    write_demo_seed,
)

SECRET = "sk-ant-api03-DEMO-SHOULD-NEVER-APPEAR"
MISS_TEXT = "cassette miss in replay: re-record with make test-live SUITE=demo"


def record() -> Any:
    return evals_module("demo.record")


def driver() -> Any:
    return evals_module("demo.driver")


def make_settings(**over: Any) -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
        anthropic_api_key=SECRET,
        **over,
    )


# --- the clock ---------------------------------------------------------------------------------------
def makefile_fixed_now() -> str:
    text = "\n".join(expand("demo", makefile_recipes()))
    m = re.search(r"HARBORLINE_FIXED_NOW=(\S+)", text)
    assert m, "make demo does not set HARBORLINE_FIXED_NOW"
    return m.group(1)


def test_the_demo_clock_is_in_the_case_file_and_equals_the_make_demo_clock() -> None:
    raw = json.loads((EVALS / "demo" / "cases.json").read_text(encoding="utf-8"))
    assert "clock" in raw, "evals/demo/cases.json has no top-level clock"
    clock = record().demo_clock()
    assert clock == datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
    assert clock == datetime.fromisoformat(makefile_fixed_now().replace("Z", "+00:00"))


def test_the_clock_is_timezone_aware(tmp_path: Path) -> None:
    path = tmp_path / "cases.json"
    path.write_text(json.dumps({"clock": "2026-12-08T10:00:00", "cases": []}), encoding="utf-8")
    with pytest.raises(ValueError):  # noqa: PT011
        record().demo_clock(path)


# --- the case context -----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("message_id", "case_id"),
    [
        ("<demo-1@jones-and-sons.example>", "demo-1"),
        ("demo-4@x.example", "demo-4"),
        ("<demo-2@a.b>", "demo-2"),
    ],
)
def test_the_case_id_is_the_demo_n_of_the_message_id(message_id: str, case_id: str) -> None:
    assert record().case_id_of(message_id) == case_id


@pytest.mark.parametrize("message_id", ["<abc@x.example>", "", "<demo-@x>", "<xdemo-1@x>"])
def test_a_message_id_without_a_demo_number_is_refused(message_id: str) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        record().case_id_of(message_id)


def test_the_message_ids_of_the_four_emails_give_the_four_case_ids() -> None:
    import email
    import email.policy

    for case in demo_cases():
        msg = email.message_from_bytes(
            (EVALS / "demo" / case["eml"]).read_bytes(), policy=email.policy.default
        )
        assert record().case_id_of(str(msg["Message-ID"])) == case["id"]


def test_each_job_runs_in_the_demo_case_context_of_its_case() -> None:
    seen: list[tuple[str, tuple[str, str]]] = []

    async def job(case: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        seen.append((case["id"], current_case()))

    asyncio.run(record().run_cases(demo_cases(), job))
    assert seen == [(c["id"], ("demo", c["id"])) for c in demo_cases()]
    assert current_case() == ("adhoc", "-"), "the context ends with the run"


def test_the_context_ends_when_a_job_raises() -> None:
    async def job(case: dict[str, Any]) -> None:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        asyncio.run(record().run_cases(demo_cases(), job))
    assert current_case() == ("adhoc", "-")


# --- the suite in evals.run ---------------------------------------------------------------------------
def test_the_demo_suite_is_registered_named_only_and_a_reasoning_suite() -> None:
    run = evals_module("run")
    assert "demo" in run.SUITES and run.SUITES["demo"].name == "demo"
    assert "demo" in run.NAMED_ONLY_SUITES
    assert "demo" in run.REASONING_SUITES
    assert set(run.SUITES) <= set(run.NAMED_ONLY_SUITES) | {
        "classifier",
        "bitext-dev",
        "bitext-test",
    }


def test_make_eval_never_runs_the_demo_suite() -> None:
    text = "\n".join(expand("eval", makefile_recipes()))
    assert not re.search(r"--suite\s+demo\b", text)
    assert "evals.demo" not in text


def test_a_recording_of_the_demo_suite_is_batched_at_twenty_cents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fakes.fake_chat_model import FakeChatModel

    run = evals_module("run")
    kwargs_seen: list[dict[str, Any]] = []
    real = run.Ledger

    def spy(*a: Any, **kw: Any) -> Any:
        kwargs_seen.append(kw)
        return real(*a, **kw)

    async def fake_run(model: Any, **_k: Any) -> Any:
        return run.SuiteReport(suite="demo", cases=0, passed=0, failures=[], misses=[])

    monkeypatch.setattr(run, "Ledger", spy)
    monkeypatch.setattr(run.SUITES["demo"], "run", fake_run)
    results = tmp_path / "results"
    results.mkdir()
    rc = run.main(
        ["--suite", "demo", "--record"],
        settings=make_settings(),
        cassette_root=tmp_path / "c",
        ledger_path=tmp_path / "ledger.jsonl",
        inner_factory=lambda *a, **k: FakeChatModel(responses=[]),
        results_dir=results,
    )
    assert rc == 0
    caps = kwargs_seen[0]["caps"]
    assert caps.run_micro_usd == run.BATCH_CAP_MICRO_USD == 200_000
    assert kwargs_seen[0]["phase"] == "M10"


# --- the Makefile ---------------------------------------------------------------------------------------
def test_make_test_live_is_still_the_only_recording_target_and_names_the_demo_suite() -> None:
    recipes = makefile_recipes()
    assert [t for t, (_d, body) in recipes.items() if any("--record" in x for x in body)] == [
        "test-live"
    ]
    text = MAKEFILE.read_text(encoding="utf-8")
    help_line = next(x for x in text.splitlines() if x.startswith("test-live:"))
    assert re.search(r"\bdemo\b", help_line), "make test-live help does not list SUITE=demo"


def test_make_test_live_records_the_demo_suite_with_the_same_command() -> None:
    body = "\n".join(makefile_recipes()["test-live"][1])
    assert "evals.run --suite '$(SUITE)'" in body and "--record" in body


def test_make_demo_has_no_record_flag_and_no_key() -> None:
    text = "\n".join(expand("demo", makefile_recipes()))
    for forbidden in ("--record", "ANTHROPIC", "test-live", "MODEL_MODE=live"):
        assert forbidden not in text


def test_make_demo_recreates_commerce_mcp_before_the_driver() -> None:
    lines = expand("demo", makefile_recipes())
    recreate = [i for i, x in enumerate(lines) if "commerce-mcp" in x and "--force-recreate" in x]
    run_driver = [i for i, x in enumerate(lines) if "evals.demo.driver" in x]
    assert recreate and run_driver, "make demo must recreate commerce-mcp (a fresh fake ERP)"
    assert recreate[0] < run_driver[0]
    assert "HARBORLINE_FIXED_NOW=" in lines[recreate[0]], "it comes back up with the demo clock"
    assert "ERP_ADAPTER=fake" in lines[recreate[0]]
    assert not re.search(r"down\s+-v|rm\s+-rf|volume", lines[recreate[0]])


# --- preflight refusals ---------------------------------------------------------------------------------
class FakeProbes:
    def __init__(
        self,
        *,
        alive: bool = False,
        as_of: date = date(2026, 12, 8),
        claims: dict[str, int] | None = None,
        database: str = "harborline_demo",
    ) -> None:
        self.database = database
        self.alive = alive
        self.as_of = as_of
        self.claims = claims or {}

    def worker_alive(self) -> bool:
        return self.alive

    def fx_as_of(self) -> date:
        return self.as_of

    def current_database(self) -> str:
        return self.database

    def claims_for_order(self, so_no: str) -> int:
        return self.claims.get(so_no, 0)


def default_ids(settings: Settings) -> dict[str, str]:
    return {"fast": settings.model_fast, "reasoning": settings.model_reasoning}


def refusals(settings: Settings, probes: Any, model_ids: dict[str, str] | None = None) -> list[str]:
    # the preflight reads a seed: the test's own, never the generated data/build
    with tempfile.TemporaryDirectory() as tmp:
        return record().refusals(
            settings,
            model_ids=model_ids or default_ids(settings),
            probes=probes,
            seed_dir=write_demo_seed(Path(tmp) / "seed"),
        )


def test_a_clean_stack_has_no_refusal() -> None:
    assert refusals(make_settings(), FakeProbes()) == []


def test_router_model_ids_that_are_not_the_settings_defaults_are_refused() -> None:
    s = make_settings()
    out = refusals(s, FakeProbes(), {"fast": "claude-haiku-4", "reasoning": s.model_reasoning})
    assert len(out) == 1 and "fast" in out[0] and "model" in out[0].lower()
    out = refusals(s, FakeProbes(), {"fast": s.model_fast, "reasoning": "other-model"})
    assert len(out) == 1 and "reasoning" in out[0]


def test_another_live_worker_is_refused_and_the_message_says_to_stop_it() -> None:
    out = refusals(make_settings(), FakeProbes(alive=True))
    assert len(out) == 1 and "worker" in out[0].lower() and "stop" in out[0].lower()


def test_a_stale_fx_date_is_refused_and_the_message_names_both_dates() -> None:
    out = refusals(make_settings(), FakeProbes(as_of=date(2026, 12, 21)))
    assert len(out) == 1
    assert "2026-12-21" in out[0] and "2026-12-08" in out[0]


def test_an_existing_claim_for_the_demo_2_order_is_refused() -> None:
    order = next(c for c in demo_cases() if c["id"] == "demo-2")["seed"]["so_no"]
    out = refusals(make_settings(), FakeProbes(claims={order: 1}))
    assert len(out) == 1 and order in out[0] and "commerce-mcp" in out[0]


def test_every_refusal_is_reported_not_only_the_first() -> None:
    s = make_settings()
    order = next(c for c in demo_cases() if c["id"] == "demo-2")["seed"]["so_no"]
    out = refusals(
        s,
        FakeProbes(alive=True, as_of=date(2026, 1, 1), claims={order: 2}),
        {"fast": "x", "reasoning": "y"},
    )
    assert len(out) >= 4


@pytest.mark.parametrize(
    "probes",
    [
        FakeProbes(alive=True),
        FakeProbes(as_of=date(2026, 1, 1)),
        FakeProbes(claims={"SO-2026-14903": 1}),
    ],
)
def test_no_refusal_message_holds_a_secret(probes: FakeProbes) -> None:
    out = refusals(make_settings(), probes, {"fast": "x", "reasoning": "y"})
    assert out and SECRET not in "\n".join(out)


class Runner:
    def __init__(self, tool_results: list[dict[str, Any]] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.tool_results = tool_results if tool_results is not None else [{"tool": "t", "v": 1}]

    async def __call__(self, cases: Any, *, record: bool, clock: datetime) -> Any:
        self.calls.append({"cases": len(cases), "record": record, "clock": clock})
        return record_module().RunResult(
            misses={},
            tool_results=self.tool_results,
            outcomes={
                str(c["id"]): f"{c['title']}: ok [ok]" for c in cases
            },  # M6.4: all as expected
        )


def record_module() -> Any:
    return record()


def run_main(
    tmp_path: Path, probes: Any, *argv: str, runner: Runner | None = None
) -> tuple[int, list[str], Runner, Path]:
    lines: list[str] = []
    r = runner or Runner()
    recorded = tmp_path / "recorded.json"
    rc = record().main(
        list(argv),
        settings=make_settings(),
        probes=probes,
        runner=r,
        recorded_path=recorded,
        seed_dir=write_demo_seed(tmp_path / "seed"),  # M6.4: the preflight reads a seed
        out=lines.append,
    )
    return rc, lines, r, recorded


@pytest.mark.parametrize(
    "probes",
    [
        FakeProbes(alive=True),
        FakeProbes(as_of=date(2026, 1, 1)),
        FakeProbes(claims={"SO-2026-14903": 1}),
    ],
)
def test_a_refusal_exits_non_zero_runs_nothing_and_writes_nothing(
    tmp_path: Path, probes: FakeProbes
) -> None:
    rc, lines, runner, recorded = run_main(tmp_path, probes, "--record")
    assert rc != 0 and runner.calls == [] and not recorded.exists()
    assert lines and SECRET not in "\n".join(lines)


def test_a_clean_recording_runs_with_record_on_and_writes_the_fingerprint(tmp_path: Path) -> None:
    results = [{"tool": "get_order_status", "result": {"so_no": "SO-1", "status": "DELIVERED"}}]
    rc, lines, runner, recorded = run_main(
        tmp_path, FakeProbes(), "--record", runner=Runner(results)
    )
    assert rc == 0 and runner.calls == [
        {"cases": 4, "record": True, "clock": record().demo_clock()}
    ]
    doc = json.loads(recorded.read_text(encoding="utf-8"))
    assert set(doc) == {"fingerprint", "clock", "case_ids", "suite"}
    assert doc["fingerprint"] == record().fingerprint(results)
    assert doc["case_ids"] == ["demo-1", "demo-2", "demo-3", "demo-4"] and doc["suite"] == "demo"
    assert doc["clock"] == "2026-12-08T10:00:00Z"
    assert SECRET not in "\n".join(lines)


def test_a_replay_on_the_host_reports_misses_per_case_and_writes_nothing(tmp_path: Path) -> None:
    class MissRunner(Runner):
        async def __call__(self, cases: Any, *, record: bool, clock: datetime) -> Any:
            await super().__call__(cases, record=record, clock=clock)
            return record_module().RunResult(
                misses={"demo-2": ["draft_reply"], "demo-4": ["classifier", "guard_output"]},
                tool_results=[],
            )

    rc, lines, runner, recorded = run_main(tmp_path, FakeProbes(), runner=MissRunner())
    assert rc != 0 and runner.calls[0]["record"] is False and not recorded.exists()
    text = "\n".join(lines)
    assert "demo-2" in text and "demo-4" in text and "demo-1" not in text.replace("demo-1:", "")
    assert "draft_reply" in text


def test_a_replay_without_misses_exits_zero(tmp_path: Path) -> None:
    rc, _lines, runner, recorded = run_main(tmp_path, FakeProbes())
    assert rc == 0 and runner.calls[0]["record"] is False and not recorded.exists()


def test_recording_without_a_key_is_refused(tmp_path: Path) -> None:
    lines: list[str] = []
    runner = Runner()
    rc = record().main(
        ["--record"],
        settings=make_settings().model_copy(update={"anthropic_api_key": None}),
        probes=FakeProbes(),
        runner=runner,
        recorded_path=tmp_path / "r.json",
        out=lines.append,
    )
    assert rc != 0 and runner.calls == []


# --- the fingerprint ------------------------------------------------------------------------------------
json_values = st.recursive(
    st.none() | st.booleans() | st.integers(-(10**6), 10**6) | st.text(max_size=8),
    lambda c: st.lists(c, max_size=3) | st.dictionaries(st.text(max_size=5), c, max_size=3),
    max_leaves=8,
)
results_st = st.lists(
    st.fixed_dictionaries({"tool": st.sampled_from(["a", "b", "c"]), "result": json_values}),
    max_size=5,
)


@given(results=results_st)
def test_property_the_fingerprint_ignores_key_order_and_is_a_sha256_hex(
    results: list[dict[str, Any]],
) -> None:
    flipped = [dict(reversed(list(r.items()))) for r in results]
    fp = record().fingerprint(results)
    assert fp == record().fingerprint(flipped)
    assert re.fullmatch(r"[0-9a-f]{64}", fp)


@given(results=results_st.filter(bool), data=st.data())
def test_property_the_fingerprint_changes_with_any_value(
    results: list[dict[str, Any]], data: st.DataObject
) -> None:
    i = data.draw(st.integers(0, len(results) - 1))
    changed = [dict(r) for r in results]
    changed[i]["result"] = {"changed": [results[i]["result"], "x"]}
    assert record().fingerprint(results) != record().fingerprint(changed)


def test_the_fingerprint_names_a_date_drift() -> None:
    a = [{"tool": "get_fx_rate", "result": {"as_of": "2026-12-08", "rate": "1.08"}}]
    b = [{"tool": "get_fx_rate", "result": {"as_of": "2026-12-21", "rate": "1.08"}}]
    assert record().fingerprint(a) != record().fingerprint(b)


def test_write_recorded_roundtrips(tmp_path: Path) -> None:
    path = tmp_path / "recorded.json"
    clock = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
    record().write_recorded(path, fingerprint="ab" * 32, clock=clock, case_ids=["demo-1"])
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc == {
        "fingerprint": "ab" * 32,
        "clock": "2026-12-08T10:00:00Z",
        "case_ids": ["demo-1"],
        "suite": "demo",
    }


# --- the driver: drift and misses -------------------------------------------------------------------------
def test_the_driver_accepts_a_matching_fingerprint(tmp_path: Path) -> None:
    path = tmp_path / "recorded.json"
    record().write_recorded(
        path, fingerprint="a" * 64, clock=record().demo_clock(), case_ids=["demo-1"]
    )
    assert driver().check_recorded(path, "a" * 64) == []


def test_the_driver_names_the_drift_and_the_way_out(tmp_path: Path) -> None:
    path = tmp_path / "recorded.json"
    record().write_recorded(
        path, fingerprint="a" * 64, clock=record().demo_clock(), case_ids=["demo-1"]
    )
    out = driver().check_recorded(path, "b" * 64)
    assert len(out) == 1 and "make test-live SUITE=demo" in out[0]
    assert "drift" in out[0].lower() or "differ" in out[0].lower()


def test_the_driver_reports_a_missing_recorded_file(tmp_path: Path) -> None:
    out = driver().check_recorded(tmp_path / "nope.json", "a" * 64)
    assert len(out) == 1 and "recorded.json" in out[0] and "make test-live SUITE=demo" in out[0]


def test_the_driver_main_checks_the_recording_before_it_posts() -> None:
    source = (REPO / "evals" / "demo" / "driver.py").read_text(encoding="utf-8")
    main_src = source[source.index("def main(") :]
    assert "check_recorded(" in main_src
    assert main_src.index("check_recorded(") < main_src.index("run_demo(")


def obs(**over: Any) -> Any:
    base: dict[str, Any] = {
        "case_id": "demo-1",
        "ticket_status": "human_review",
        "review_reason": "model_unavailable",
        "flags": (),
        "approvals_given": 0,
        "executed_writes": (),
        "credit_note_ref": None,
        "mailpit_to": (),
        "mailpit_subjects": (),
    }
    base.update(over)
    return driver().Observation(**base)


def test_a_model_unavailable_outcome_prints_the_cassette_miss_and_how_to_fix_it() -> None:
    cases = demo_cases()[:1]
    (line,) = driver().outcome_lines(cases, [obs()])
    assert MISS_TEXT in line
    assert not line.endswith(" [ok]"), "a miss is never a pass"
    assert SECRET not in line


def test_another_wrong_outcome_does_not_claim_a_cassette_miss() -> None:
    cases = demo_cases()[:1]
    (line,) = driver().outcome_lines(cases, [obs(review_reason="no_grounding")])
    assert MISS_TEXT not in line
