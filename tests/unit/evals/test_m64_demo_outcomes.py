# ruff: noqa: PT018, E501
"""M6.4 demo: a failed outcome fails the recording; the demo emails name the order's own SKU.

The first live demo run printed two failed outcome lines and the suite still said 4/4, because
`evals.demo.suite` counted only cassette misses. Pinned here (no live call):

1. `RunResult.outcomes` (case id -> the driver's outcome line) decides: a line that does not end
   " [ok]", or no line at all, is a failure. `execute` then exits non-zero, writes no
   `recorded.json`, and says which case; `DemoSuite` reports `passed = cases - failed`, the line in
   `failures`, a non-zero `metrics["exit"]`. Refusals and cassette misses stay as they are.
2. demo-2 claims an article by the SKU `get_order` answers (the seed's `product_ref` `P-85123A` is
   the product's ref, its `sku` is `85123A`), at most the ordered quantity, at the order's price.
3. demo-1 asks one narrow question; demo-2 has its own photo: no demo attachment equals any image
   fixture of the evals (the recorder keys vision cassettes by image bytes).
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
from test_m64_demo_recording import FakeProbes, Runner, record_module, run_main

from fakes.m64_env import EVALS, REPO, demo_cases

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
    only = lines["85123A"]
    assert "P-85123A" not in body, "the seed's product_ref is not what get_order answers"
    assert f"EUR {only['price_unit_minor'] / 100:.2f} each" in body
    assert f"EUR {only['price_unit_minor'] * 144 / 100:.2f}" in body and "770.40" in body


def test_the_claimed_lines_are_what_the_generated_seed_holds_for_the_order() -> None:
    build = REPO / "data" / "build"
    if not (build / "order_lines.jsonl").is_file():
        pytest.skip(
            "data/build is generated (make data) and not in this checkout; the email pin above runs everywhere"
        )
    case = demo_cases()[1]
    so_no = case["seed"]["so_no"]
    rows = [
        json.loads(x) for x in (build / "order_lines.jsonl").read_text().splitlines() if x.strip()
    ]
    products = {
        p["ref"]: p["sku"]
        for p in map(json.loads, (build / "products.jsonl").read_text().splitlines())
        if p
    }
    held = {products[r["product_ref"]]: r for r in rows if r["order_ref"] == so_no}
    for line in case["seed"]["claim_lines"]:
        row = held[line["sku"]]
        assert (
            row["qty"] == line["qty_ordered"]
            and row["price_unit_minor"] == line["price_unit_minor"]
        )


# --- 3. the narrowed order-status question and the photo's own bytes -------------------------------
def test_demo_1_asks_one_narrow_question() -> None:
    body = body_of(demo_cases()[0])
    assert (
        "Could you confirm whether our order with PO JO-1012 has already shipped? A short answer is enough."
        in body
    )
    assert demo_cases()[0]["seed"]["po_no"] == "JO-1012"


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
