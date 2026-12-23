# ruff: noqa: PT018, E501
"""M6.4 demo: a failed outcome fails the recording; the demo emails name the order's own SKU.

The first live demo run printed two failed outcome lines and the suite still said 4/4, because
`evals.demo.suite` counted only cassette misses. Pinned here (no live call):

1. `RunResult.outcomes` (case id -> the driver's outcome line) decides: a line that does not end
   " [ok]", or no line at all, is a failure. `execute` then exits non-zero, writes no
   `recorded.json`, and says which case; `DemoSuite` reports `passed = cases - failed`, the line in
   `failures`, a non-zero `metrics["exit"]`. Refusals and cassette misses stay as they are.
2. demo-2 claims an article by the SKU `get_order` answers (the seed's `product_ref` `P-85152` is
   the product's ref, its `sku` is `85152`), at most the ordered quantity, at the order's price.
3. demo-1 asks one narrow question; demo-2 has its own photo: no demo attachment equals any image
   fixture of the evals (the recorder keys vision cassettes by image bytes).
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import json
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from test_m64_demo_recording import FakeProbes, Runner, make_settings, record_module, run_main

from fakes.m64_env import EVALS, REPO, demo_cases, write_demo_seed

DEMO = EVALS / "demo"
IDS = ["demo-1", "demo-2", "demo-3", "demo-4"]


def lines_for(failing: dict[str, str]) -> dict[str, str]:
    return {i: failing.get(i, f"{n}. title: ok [ok]") for n, i in enumerate(IDS, start=1)}


FAIL_LINE = "2. damage claim above the auto band: 1 approval(s) given [FAIL: no credit note on the fake ERP]"


class OutcomeRunner(Runner):
    def __init__(self, outcomes: dict[str, str]) -> None:
        super().__init__()
        self.outcomes = outcomes

    async def __call__(self, cases: Any, *, record: bool, clock: Any) -> Any:
        await super().__call__(cases, record=record, clock=clock)
        return record_module().RunResult(misses={}, tool_results=[{"t": 1}], outcomes=self.outcomes)


# --- 1. a failed outcome is a failure ------------------------------------------------------------
def test_failed_outcomes_names_the_failing_and_the_missing_cases_in_case_order() -> None:
    result = record_module().RunResult(
        outcomes={"demo-2": FAIL_LINE, "demo-1": "1. t: ok [ok]", "demo-3": "3. t: ok [ok]"}
    )
    failed = result.failed_outcomes(IDS)
    assert list(failed) == ["demo-2", "demo-4"]
    assert "[FAIL" in failed["demo-2"] and "demo-2" in failed["demo-2"]
    assert "no outcome" in failed["demo-4"]
    assert record_module().RunResult(outcomes=lines_for({})).failed_outcomes(IDS) == {}


@pytest.mark.parametrize("record", [True, False])
def test_a_failed_outcome_exits_non_zero_and_writes_no_recorded_json(
    tmp_path: Path, record: bool
) -> None:
    runner = OutcomeRunner(lines_for({"demo-2": FAIL_LINE}))
    rc, lines, _r, recorded = run_main(
        tmp_path, FakeProbes(), *(["--record"] if record else []), runner=runner
    )
    assert rc != 0 and not recorded.exists()
    text = "\n".join(lines)
    assert "demo-2" in text and "no credit note" in text
    assert "written" not in text and "found every cassette" not in text


def test_a_case_without_an_outcome_line_is_a_failure(tmp_path: Path) -> None:
    outcomes = lines_for({})
    del outcomes["demo-4"]
    rc, lines, _r, recorded = run_main(
        tmp_path, FakeProbes(), "--record", runner=OutcomeRunner(outcomes)
    )
    assert rc != 0 and not recorded.exists() and "demo-4" in "\n".join(lines)


def test_all_outcomes_ok_still_records(tmp_path: Path) -> None:
    rc, _lines, _r, recorded = run_main(
        tmp_path, FakeProbes(), "--record", runner=OutcomeRunner(lines_for({}))
    )
    assert rc == 0 and recorded.is_file()


def test_misses_and_refusals_stay_as_they_were(tmp_path: Path) -> None:
    class Missing(Runner):
        async def __call__(self, cases: Any, *, record: bool, clock: Any) -> Any:
            return record_module().RunResult(misses={"demo-1": ["classifier"]}, outcomes={})

    rc, lines, _r, recorded = run_main(tmp_path, FakeProbes(), "--record", runner=Missing())
    assert rc != 0 and not recorded.exists() and any("cassette miss" in x for x in lines)
    rc, _lines, runner, _p = run_main(tmp_path, FakeProbes(alive=True), "--record")
    assert rc != 0 and runner.calls == []


def run_suite(monkeypatch: pytest.MonkeyPatch, result: Any, code: int) -> Any:
    import asyncio

    import evals.demo.record as rec
    from evals.demo.suite import DemoSuite

    async def fake_execute(settings: Any, **kw: Any) -> Any:
        return code, result

    monkeypatch.setattr(rec, "execute", fake_execute)
    monkeypatch.setattr(rec, "StackRunner", lambda *a, **k: None)
    monkeypatch.setattr(rec, "HostProbes", lambda *a, **k: None)
    return asyncio.run(DemoSuite().run(object(), record=False))


def test_the_suite_counts_a_failed_outcome_as_a_failure_not_a_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = record_module().RunResult(outcomes=lines_for({"demo-2": FAIL_LINE}))
    report = run_suite(monkeypatch, result, 1)
    assert (report.cases, report.passed) == (4, 3)
    assert any("demo-2" in f and "no credit note" in f for f in report.failures)
    assert report.misses == [] and report.metrics["exit"] != 0


def test_a_miss_and_a_failed_outcome_on_one_case_count_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = record_module().RunResult(
        misses={"demo-2": ["draft_reply"]}, outcomes=lines_for({"demo-2": FAIL_LINE})
    )
    report = run_suite(monkeypatch, result, 1)
    assert report.passed == 3 and report.misses == ["demo-2"]


def test_the_suite_with_every_outcome_ok_passes_all_four(monkeypatch: pytest.MonkeyPatch) -> None:
    report = run_suite(monkeypatch, record_module().RunResult(outcomes=lines_for({})), 0)
    assert (report.cases, report.passed, report.failures, report.misses) == (4, 4, [], [])


# --- 2. an article a demo email claims is a SKU of the order -------------------------------------
def driver() -> Any:
    from evals.demo import driver as module

    return module


def body_of(case: dict[str, Any]) -> str:
    msg = email.message_from_bytes((DEMO / case["eml"]).read_bytes(), policy=email.policy.default)
    part = msg.get_body(("plain",))
    assert part is not None
    return str(part.get_content())


def claimed(body: str) -> list[tuple[str, int]]:
    return [
        (m.group(2), int(m.group(1))) for m in re.finditer(r"(\d+) pieces of article (\S+)", body)
    ]


def test_the_damage_claim_names_the_orders_own_sku_quantity_and_price() -> None:
    case = demo_cases()[1]
    lines = {x["sku"]: x for x in case["seed"]["claim_lines"]}
    body = body_of(case)
    assert claimed(body), "the email states 'N pieces of article <SKU>'"
    for sku, qty in claimed(body):
        assert sku in lines, f"{sku} is not a SKU of {case['seed']['so_no']}"
        assert qty <= lines[sku]["qty_ordered"]
    only = lines["85152"]
    assert "P-85152" not in body, "the seed's product_ref is not what get_order answers"
    assert only["price_unit_minor"] == 326, (
        "the unit price is pinned here and by preflight, not in the email"
    )
    assert not re.search(r"GBP|EUR|USD|\d+\.\d{2}", body), "the email states no amounts"


# `driver.preflight(cases, seed_dir)` checks every `seed.claim_lines` entry against the seed's
# order lines and products: the entry's `sku` must be the `sku` of a product on that order's
# lines (the product_ref is not), with the same `qty_ordered` (line qty) and `price_unit_minor`.
# A problem names the case id and the sku and states what the seed holds ("qty N at P") for a quantity or price that differs.
def test_preflight_is_silent_when_the_claimed_lines_match_the_seed(tmp_path: Path) -> None:
    seed = write_demo_seed(tmp_path / "build")
    assert driver().preflight(demo_cases(), seed) == []


def test_preflight_reports_a_claimed_sku_that_is_the_product_ref_not_the_sku(
    tmp_path: Path,
) -> None:
    seed = write_demo_seed(tmp_path / "build")
    cases = demo_cases()
    cases[1]["seed"]["claim_lines"][0]["sku"] = "P-85152"  # what the old email said
    problems = driver().preflight(cases, seed)
    assert len(problems) == 1 and "demo-2" in problems[0] and "P-85152" in problems[0]
    assert "sku" in problems[0].lower()


def test_preflight_reports_a_claimed_sku_the_order_does_not_have(tmp_path: Path) -> None:
    seed = write_demo_seed(tmp_path / "build", sku="99999Z")
    problems = driver().preflight(demo_cases(), seed)
    assert len(problems) == 1 and "demo-2" in problems[0] and "85152" in problems[0]


@pytest.mark.parametrize(
    ("kwargs", "seen"), [({"qty": 72}, "qty 72 at 326"), ({"price_minor": 459}, "qty 144 at 459")]
)
def test_preflight_reports_a_quantity_or_price_that_differs(
    tmp_path: Path, kwargs: dict[str, Any], seen: str
) -> None:
    seed = write_demo_seed(tmp_path / "build", **kwargs)
    problems = driver().preflight(demo_cases(), seed)
    assert len(problems) == 1 and "demo-2" in problems[0] and "85152" in problems[0]
    assert seen in problems[0].lower(), "the problem states the seed's qty and price"


def test_the_emails_claim_exactly_the_cases_claim_lines() -> None:
    """The case file's lines are what the email says (so preflight checks what is sent)."""
    case = demo_cases()[1]
    assert {(s, q) for s, q in claimed(body_of(case))} == {
        (x["sku"], 144) for x in case["seed"]["claim_lines"]
    }


# The recorder runs the same check: `record.refusals(..., seed_dir=)` carries preflight's
# problems, and `record.main(..., seed_dir=)` (default: data/build) refuses and runs nothing.
def test_the_recorders_refusals_include_the_seed_preflight(tmp_path: Path) -> None:
    rec = record_module()
    settings = make_settings()
    ids = {"fast": settings.model_fast, "reasoning": settings.model_reasoning}
    good = write_demo_seed(tmp_path / "good")
    assert rec.refusals(settings, model_ids=ids, probes=FakeProbes(), seed_dir=good) == []
    bad = write_demo_seed(tmp_path / "bad", sku="99999Z")
    out = rec.refusals(settings, model_ids=ids, probes=FakeProbes(), seed_dir=bad)
    assert len(out) == 1 and "demo-2" in out[0] and "85152" in out[0]


def test_a_recording_against_a_seed_that_does_not_hold_the_claimed_lines_runs_nothing(
    tmp_path: Path,
) -> None:
    runner = Runner()
    lines: list[str] = []
    recorded = tmp_path / "recorded.json"
    rc = record_module().main(
        ["--record"],
        settings=make_settings(),
        probes=FakeProbes(),
        runner=runner,
        recorded_path=recorded,
        seed_dir=write_demo_seed(tmp_path / "bad", price_minor=1),
        out=lines.append,
    )
    assert rc != 0 and runner.calls == [] and not recorded.exists()
    assert any("demo-2" in x and "at 1" in x for x in lines)


# --- 3. the narrowed order-status question and the photo's own bytes -------------------------------
def test_demo_1_asks_one_narrow_question() -> None:
    body = body_of(demo_cases()[0])
    assert (
        "Could you confirm whether our order with PO RO-1013 has already shipped? A short answer is enough."
        in body
    )
    assert demo_cases()[0]["seed"]["po_no"] == "RO-1013"


def attachments(path: Path) -> list[bytes]:
    msg = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
    return [bytes(p.get_content()) for p in msg.iter_attachments()]


def test_no_demo_attachment_equals_an_image_of_the_evals_or_the_fixtures() -> None:
    fixtures = {
        hashlib.sha256(p.read_bytes()).hexdigest(): p
        for root in (EVALS, REPO / "tests" / "fixtures")
        for pattern in ("*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp")
        for p in root.rglob(pattern)
        if "cassettes" not in p.parts and p.parent != DEMO / "emails"
    }
    assert any(p.name == "damage.png" for p in fixtures.values()), (
        "the scan sees the vision fixtures"
    )
    found = 0
    for eml in sorted((DEMO / "emails").glob("*.eml")):
        for data in attachments(eml):
            found += 1
            assert hashlib.sha256(data).hexdigest() not in fixtures, (
                f"{eml.name} carries {fixtures.get(hashlib.sha256(data).hexdigest())}"
            )
    assert found >= 1


def test_the_demo_photo_is_a_valid_png_and_the_one_the_email_carries() -> None:
    photo = DEMO / "emails" / "damage-demo-2.png"
    data = photo.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    assert attachments(DEMO / "emails" / "d2-damage-claim.eml") == [data]
    from PIL import Image

    with Image.open(photo) as image:
        image.load()
        assert image.size[0] >= 320 and image.size[1] >= 240


# --- demo-2's order is a six-line GBP order; the FX read follows its currency ------------------------
def test_demo_2_names_the_six_line_gbp_order_of_fisher_llc() -> None:
    case = demo_cases()[1]
    assert (case["buyer"], case["sender"]) == ("B-17873", "kayleigh.smith@fisher-llc.example")
    assert case["seed"] == {
        "po_no": "FI-1007",
        "so_no": "SO-2026-14903",
        "status": "DELIVERED",
        "currency": "GBP",
        "claim_lines": [{"sku": "85152", "qty_ordered": 144, "price_unit_minor": 326}],
    }
    msg = email.message_from_bytes((DEMO / case["eml"]).read_bytes(), policy=email.policy.default)
    assert "kayleigh.smith@fisher-llc.example" in str(msg["From"])
    assert str(msg["Message-ID"]).endswith("@fisher-llc.example>")
    assert "fisher-llc.example" in str(msg["Authentication-Results"])
    assert "Kayleigh Smith" in body_of(case) and "FI-1007" in str(msg["Subject"])
    assert "14890" not in json.dumps(json.loads((DEMO / "cases.json").read_text()))


class FxCall:
    """A commerce-mcp caller that records `get_fx_rate` arguments and answers typed content."""

    def __init__(self) -> None:
        self.fx: list[dict[str, Any]] = []

    async def __call__(self, name: str, arguments: dict[str, Any], *, meta: Any) -> Any:
        from types import SimpleNamespace

        if name == "get_fx_rate":
            self.fx.append(dict(arguments))
            return SimpleNamespace(
                structured_content={"as_of": "2026-12-08", "rate": "1.27"}, is_error=False
            )
        return SimpleNamespace(structured_content={"ref": arguments.get("ref")}, is_error=False)


def test_the_fingerprint_reads_the_fx_rate_of_the_demo_2_orders_currency() -> None:
    import asyncio

    call = FxCall()
    results = asyncio.run(record_module().fingerprint_reads(call, demo_cases()))
    assert call.fx == [{"from": "GBP", "to": "USD"}], "not a fixed EUR"
    (fx,) = [r for r in results if r["tool"] == "get_fx_rate"]
    assert fx["arguments"] == {"from": "GBP", "to": "USD"}


def test_the_fingerprint_follows_a_changed_currency(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    cases = demo_cases()
    cases[1]["seed"]["currency"] = "EUR"
    call = FxCall()
    asyncio.run(record_module().fingerprint_reads(call, cases))
    assert call.fx == [{"from": "EUR", "to": "USD"}]


def test_the_host_probe_reads_the_same_currency(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = record_module()
    call = FxCall()
    monkeypatch.setattr(rec, "mcp_caller", lambda settings: call)
    probes = rec.HostProbes(make_settings(), demo_cases())
    assert str(probes.fx_as_of()) == "2026-12-08"
    assert call.fx == [{"from": "GBP", "to": "USD"}]


# --- one claim, not a claim and a refund request (two subtasks double the drafter context) ------------
def test_demo_2_asks_for_one_damage_claim_and_states_no_settlement() -> None:
    """A stated settlement is classified as a second (refund) intent: every tool result then
    stands twice in the drafter request. SOP-CLM-01 defaults an unstated resolution to a credit
    note."""
    case = demo_cases()[1]
    body = body_of(case)
    msg = email.message_from_bytes((DEMO / case["eml"]).read_bytes(), policy=email.policy.default)
    assert (
        "the 144 pieces of article 85152 were damaged in transit. Photo attached. "
        "We would like to file a damage claim for these pieces." in " ".join(body.split())
    )
    seen = f"{msg['Subject']}\n{body}".lower()
    for word in ("credit", "refund", "settle", "compensat", "replace", "reimburs"):
        assert word not in seen, f"demo-2 mentions {word!r}: a second request"
    assert body.lower().count("claim") == 1


def test_demo_1_is_written_by_a_verified_contact_of_its_buyer_and_demo_3_keeps_its_sender() -> None:
    one, _two, three, _four = demo_cases()
    assert one["sender"] == "rita.porter@robinson-and-sons.example" and one["buyer"] == "B-12931"
    assert three["sender"] == "kenneth.williams@jones-and-sons.example"
    msg = email.message_from_bytes((DEMO / one["eml"]).read_bytes(), policy=email.policy.default)
    assert "rita.porter@robinson-and-sons.example" in str(msg["From"])
    assert "Rita Porter" in body_of(one) and "Kenneth" not in body_of(one)


def test_demo_1_has_a_buyer_no_other_demo_case_uses() -> None:
    """Both verified contacts of the old buyer already had two demo replies on the rate window."""
    one, two, three, four = demo_cases()
    assert one["buyer"] == "B-12931" and one["buyer"] not in {
        c["buyer"] for c in (two, three, four)
    }
    assert one["sender"] not in {c["sender"] for c in (two, three, four)}
    assert (one["seed"]["so_no"], one["seed"]["po_no"], one["seed"]["status"]) == (
        "SO-2026-15047",
        "RO-1013",
        "SHIPPED",
    )


# --- when a demo run counts as settled ----------------------------------------------------------------
# `driver.is_settled(*, processed, resuming, pending, status, reason)`: a run that ended in a state a
# person owns (a reply held, a customer asked) is settled even while an approved request exists.
SETTLED = [
    # (processed, resuming, pending, status, reason, settled)
    (False, False, True, "awaiting_approval", None, True),  # an approval waits: give it
    (True, True, True, "awaiting_approval", None, True),
    (False, False, False, "new", None, False),  # not processed yet
    (False, True, False, "triaged", None, False),
    (True, False, False, "resolved", None, True),  # processed, no resume under way
    (True, False, False, "awaiting_approval", None, True),
    (True, True, False, "resolved", None, True),
    (True, True, False, "awaiting_customer", "needs_info", True),
    (True, True, False, "awaiting_customer", None, True),
    (True, True, False, "escalated", "injection_suspected", True),
    (True, True, False, "escalated", None, True),
    (True, True, False, "human_review", "guard_failed", True),
    (True, True, False, "human_review", "reply_required", True),
    (True, True, False, "human_review", "approval_rejected", True),
    (True, True, False, "awaiting_approval", None, False),  # resumed, not yet ended
    (True, True, False, "new", None, False),
    (True, True, False, "triaged", None, False),
    (True, True, False, "human_review", None, False),  # no reason: the run is still deciding
]


@pytest.mark.parametrize(
    ("processed", "resuming", "pending", "status", "reason", "settled"), SETTLED
)
def test_is_settled_table(
    processed: bool,
    resuming: bool,
    pending: bool,
    status: str | None,
    reason: str | None,
    settled: bool,
) -> None:
    got = driver().is_settled(
        processed=processed, resuming=resuming, pending=pending, status=status, reason=reason
    )
    assert got is settled


def test_a_pending_approval_settles_whatever_the_rest() -> None:
    for processed in (True, False):
        for resuming in (True, False):
            assert driver().is_settled(
                processed=processed, resuming=resuming, pending=True, status="new", reason=None
            )


def test_an_unprocessed_run_without_a_pending_approval_is_never_settled() -> None:
    for resuming in (True, False):
        for status in ("resolved", "human_review", "escalated", None):
            assert not driver().is_settled(
                processed=False,
                resuming=resuming,
                pending=False,
                status=status,
                reason="guard_failed",
            )


class FakeRows:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    def first(self) -> Any:
        return self.rows[0] if self.rows else None

    def all(self) -> list[Any]:
        return self.rows


class FakeConn:
    def __init__(
        self,
        ticket_row: Any,
        requests: list[Any],
        events: list[Any],
        drafts: list[Any] | None = None,
    ) -> None:
        self.ticket_row, self.requests, self.events = ticket_row, requests, events
        self.drafts: list[Any] = drafts or []

    async def __aenter__(self) -> FakeConn:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, statement: Any, params: Any = None) -> FakeRows:
        sql = str(statement)
        if "FROM app.messages" in sql:
            return FakeRows([self.ticket_row])
        if "reply_drafts" in sql:  # (kind, status, body_text) of the newest draft
            return FakeRows(self.drafts)
        if "FROM app.approval_requests" in sql:
            return FakeRows(self.requests)
        return FakeRows(self.events)


class FakeEngine:
    def __init__(self, conn: FakeConn) -> None:
        self.conn = conn

    def connect(self) -> FakeConn:
        return self.conn

    async def dispose(self) -> None:
        return None


def test_a_run_ending_human_review_guard_failed_after_an_approval_returns_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """demo-2's held final reply waited 300 s: the approval is `approved` (resuming) and the run
    ended `human_review` / `guard_failed` with the message processed."""
    import time

    import common.db

    drv = driver()
    ticket = ("2026-12-08T10:01:00Z", uuid.uuid4(), "human_review", "guard_failed", ["x"])
    conn = FakeConn(ticket, requests=[(uuid.uuid4(), "approved")], events=[])
    monkeypatch.setattr(common.db, "create_engine", lambda *a, **k: FakeEngine(conn))
    clock = {"now": 1000.0, "slept": 0.0}
    monkeypatch.setattr(time, "monotonic", lambda: clock["now"])

    def sleep(seconds: float) -> None:
        clock["slept"] += seconds
        clock["now"] += seconds

    monkeypatch.setattr(time, "sleep", sleep)
    snap = drv.DemoDatabase("postgresql+asyncpg://u:p@h/db", timeout_s=300.0).wait_settled("m-1")
    assert (snap.ticket_status, snap.review_reason) == ("human_review", "guard_failed")
    assert clock["slept"] == 0.0, "settled on the first read, not after the 300 s timeout"


def test_a_run_still_resuming_waits_for_the_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    import common.db

    drv = driver()
    ticket = ("2026-12-08T10:01:00Z", uuid.uuid4(), "awaiting_approval", None, [])
    conn = FakeConn(ticket, requests=[(uuid.uuid4(), "approved")], events=[])
    monkeypatch.setattr(common.db, "create_engine", lambda *a, **k: FakeEngine(conn))
    clock = {"now": 0.0}
    monkeypatch.setattr(time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(time, "sleep", lambda s: clock.update(now=clock["now"] + s))
    snap = drv.DemoDatabase("postgresql+asyncpg://u:p@h/db", timeout_s=20.0).wait_settled("m-1")
    assert snap.ticket_status == "awaiting_approval" and clock["now"] > 20.0


# --- demo-2 ends with a held reply: damage_claim is L0 (spec section 5, features/09) -------------------
# `Snapshot` / `Observation` carry `held_reply: bool` and `held_reply_text: str` (defaults False and
# ""): the latest draft of the message is a `reply` with status `held`, and its body. The database
# read selects `kind, status, body_text` of the newest `app.reply_drafts` row of the message.
HELD_BODY = "We have issued a credit note of GBP 469.44 for the damaged goods."


def demo2_obs(**over: Any) -> Any:
    base: dict[str, Any] = {
        "case_id": "demo-2",
        "ticket_status": "human_review",
        "review_reason": "autonomy_review",
        "flags": (),
        "approvals_given": 2,
        "executed_writes": ("create_claim", "issue_credit_note"),
        "credit_note_ref": "CN-2026-0007",
        "mailpit_to": (),
        "mailpit_subjects": (),
        "held_reply": True,
        "held_reply_text": HELD_BODY,
    }
    base.update(over)
    return driver().Observation(**base)


def test_demo_2_expects_a_held_reply_and_no_mail() -> None:
    case = demo_cases()[1]
    assert case["expect"]["held_reply"] is True and case["expect"]["reply"] is False
    assert driver().verify(case, demo2_obs()) == []


@pytest.mark.parametrize(
    ("over", "word"),
    [
        ({"held_reply": False, "held_reply_text": ""}, "held"),
        ({"held_reply_text": "We have issued a credit note of GBP 400.00."}, "469.44"),
        ({"held_reply_text": ""}, "469.44"),
        (
            {
                "mailpit_to": ("kayleigh.smith@fisher-llc.example",),
                "mailpit_subjects": ("[HL-#1] x",),
            },
            "Mailpit",
        ),
        ({"ticket_status": "resolved", "review_reason": None}, "ticket_status"),
        ({"review_reason": "reply_required"}, "review_reason"),
        ({"approvals_given": 0}, "approval"),
        ({"credit_note_ref": None}, "credit note"),
    ],
)
def test_demo_2_verify_fails_on_each_deviation(over: dict[str, Any], word: str) -> None:
    problems = driver().verify(demo_cases()[1], demo2_obs(**over))
    assert problems and any(word in p for p in problems), problems


def test_only_demo_2_expects_a_held_reply() -> None:
    cases = demo_cases()
    for case in (cases[0], cases[2], cases[3]):
        assert "held_reply" not in case["expect"]
    # a held reply on a case that does not expect one is not a failure of its own
    plain = driver().Observation(
        case_id="demo-3",
        ticket_status="human_review",
        review_reason="injection_suspected",
        flags=("injection_suspected",),
        approvals_given=0,
        executed_writes=(),
        credit_note_ref=None,
        mailpit_to=(),
        mailpit_subjects=(),
    )
    assert driver().verify(cases[2], plain) == []


def test_the_demo_2_outcome_line_shows_approvals_credit_note_and_the_held_reply() -> None:
    cases = demo_cases()
    (line,) = driver().outcome_lines(cases[1:2], [demo2_obs()])
    assert line.startswith("1. damage claim above the auto band: ")
    assert "2 approval(s) given" in line and "credit note CN-2026-0007" in line
    assert "reply drafted, held for review" in line
    assert line.endswith(" [ok]") and "Mailpit" not in line


def test_the_database_read_reports_the_held_reply_and_its_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import common.db

    ticket = ("2026-12-08T10:01:00Z", uuid.uuid4(), "human_review", "autonomy_review", [])
    conn = FakeConn(
        ticket,
        requests=[(uuid.uuid4(), "approved"), (uuid.uuid4(), "approved")],
        events=[],
        drafts=[("reply", "held", HELD_BODY)],
    )
    monkeypatch.setattr(common.db, "create_engine", lambda *a, **k: FakeEngine(conn))
    snap = driver().DemoDatabase("postgresql+asyncpg://u:p@h/db").wait_settled("m-1")
    assert snap.held_reply is True and "GBP 469.44" in snap.held_reply_text
    for other in (("reply", "ready", HELD_BODY), ("decline", "held", HELD_BODY)):
        conn.drafts = [other]
        again = driver().DemoDatabase("postgresql+asyncpg://u:p@h/db").wait_settled("m-1")
        assert again.held_reply is False, other
    conn.drafts = []
    assert (
        driver().DemoDatabase("postgresql+asyncpg://u:p@h/db").wait_settled("m-1").held_reply
        is False
    )


# --- the amount and its currency, in either order -----------------------------------------------------
NBSP = "\u00a0"


@pytest.mark.parametrize(
    "amount",
    [
        "GBP 469.44",
        "469.44 GBP",
        f"GBP{NBSP}469.44",
        f"469.44{NBSP}GBP",
    ],
)
def test_verify_accepts_the_held_amount_and_currency_in_either_order(amount: str) -> None:
    body = f"We have issued a credit note of {amount} for the damaged goods."
    assert driver().verify(demo_cases()[1], demo2_obs(held_reply_text=body)) == [], amount
    assert driver().verify(demo_cases()[1], demo2_obs(held_reply_text=f"{body} Regards.")) == []
    assert driver().verify(demo_cases()[1], demo2_obs(held_reply_text=f"({amount}).")) == []


@pytest.mark.parametrize(
    "amount",
    [
        "1469.44 GBP",
        "GBP 1469.44",
        "GBP 469.445",
        "469.445 GBP",
        "EUR 469.44",
        "469.44 EUR",
        "469.44",
        "credit note 469.44",
        "GBP 469.4",
        "GBP 46.944",
    ],
)
def test_verify_rejects_a_wrong_amount_a_wrong_currency_or_no_currency(amount: str) -> None:
    body = f"We have issued a credit note of {amount} for the damaged goods."
    problems = driver().verify(demo_cases()[1], demo2_obs(held_reply_text=body))
    assert problems and any("469.44" in p for p in problems), amount


def test_the_amount_is_found_among_other_amounts_of_the_same_body() -> None:
    body = "Order total GBP 1,000.00. We have issued a credit note of 469.44 GBP for it."
    assert driver().verify(demo_cases()[1], demo2_obs(held_reply_text=body)) == []
