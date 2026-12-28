"""Cost ledger (M3.7, owner decisions budget + H): reservation before the call, usage after it,
caps per run / phase / project, fail closed."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.llm_api import FIXED_NOW, HAIKU, REPO, llm, make_ledger, write_prices

ledger: Any = llm("ledger")

BIG = 10**12
PHASE_CAPS = {
    "M3": 1_000_000,
    "M4": 1_000_000,
    "M5": 3_000_000,
    "M6": 3_000_000,
    "M8": 1_700_000,
    "M10": 1_000_000,
}
INT_FIELDS = (
    "input_tokens",
    "output_tokens",
    "max_output_tokens",
    "cache_write_tokens",
    "cache_read_tokens",
    "cost_micro_usd",
)


def reserve(lg: Any, *, tokens: int = 1000, out: int = 100, case: str = "c1") -> str:
    return lg.reserve(
        model=HAIKU, input_tokens=tokens, max_output_tokens=out, suite="classifier", case_id=case
    )


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


WORST_1000_100 = 150  # 1000*0.10 + 100*0.50


def test_defaults_are_the_m3_caps_and_input_limit() -> None:
    assert ledger.MAX_INPUT_TOKENS == 20_000
    caps = ledger.Caps()
    assert (caps.run_micro_usd, caps.project_micro_usd) == (250_000, 20_000_000)
    assert dict(caps.phase_micro_usd) == PHASE_CAPS


# --- refusals and their order -------------------------------------------------------------


def test_unknown_model_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    lg = make_ledger(tmp_path)
    with pytest.raises(ledger.BudgetRefused) as e:
        lg.reserve(model="gpt-x", input_tokens=1, max_output_tokens=1, suite="s", case_id="c")
    assert e.value.reason == "unknown_model"
    assert (
        not (tmp_path / "ledger.jsonl").exists() or (tmp_path / "ledger.jsonl").read_bytes() == b""
    )


def test_input_limit_boundary(tmp_path: Path) -> None:
    lg = make_ledger(tmp_path)
    reserve(lg, tokens=20_000, out=1)  # exactly at the limit is allowed
    before = (tmp_path / "ledger.jsonl").read_bytes()
    with pytest.raises(ledger.BudgetRefused) as e:
        reserve(lg, tokens=20_001, out=1)
    assert e.value.reason == "input_too_large"
    assert (tmp_path / "ledger.jsonl").read_bytes() == before


def test_unknown_model_is_checked_before_input_size(tmp_path: Path) -> None:
    lg = make_ledger(tmp_path)
    with pytest.raises(ledger.BudgetRefused) as e:
        lg.reserve(model="gpt-x", input_tokens=10**6, max_output_tokens=1, suite="s", case_id="c")
    assert e.value.reason == "unknown_model"


def test_input_size_is_checked_before_caps(tmp_path: Path) -> None:
    lg = make_ledger(tmp_path, caps=ledger.Caps(run_micro_usd=0, phase_micro_usd=0))
    with pytest.raises(ledger.BudgetRefused) as e:
        reserve(lg, tokens=20_001)
    assert e.value.reason == "input_too_large"


@pytest.mark.parametrize(
    ("caps", "reason"),
    [
        ({"run_micro_usd": WORST_1000_100 - 1}, "run_cap"),
        ({"phase_micro_usd": WORST_1000_100 - 1}, "phase_cap"),
        ({"project_micro_usd": WORST_1000_100 - 1}, "project_cap"),
    ],
)
def test_each_cap_refuses_one_micro_usd_over_and_allows_exactly_reaching(
    tmp_path: Path, caps: dict[str, int], reason: str
) -> None:
    base = {"run_micro_usd": BIG, "phase_micro_usd": BIG, "project_micro_usd": BIG}
    over = ledger.Caps(**{**base, **caps})
    lg = make_ledger(tmp_path / "over", caps=over)
    with pytest.raises(ledger.BudgetRefused) as e:
        reserve(lg)
    assert e.value.reason == reason
    exact_key = next(iter(caps))
    exact = ledger.Caps(**{**base, exact_key: WORST_1000_100})
    ok = make_ledger(tmp_path / "exact", caps=exact)
    reserve(ok)  # exactly reaching the cap is allowed
    with pytest.raises(ledger.BudgetRefused) as e2:
        reserve(ok)  # the second one would pass it
    assert e2.value.reason == reason


def test_cap_check_order_is_run_then_phase_then_project(tmp_path: Path) -> None:
    all_zero = ledger.Caps(run_micro_usd=0, phase_micro_usd=0, project_micro_usd=0)
    with pytest.raises(ledger.BudgetRefused) as e:
        reserve(make_ledger(tmp_path / "a", caps=all_zero))
    assert e.value.reason == "run_cap"
    no_phase = ledger.Caps(run_micro_usd=BIG, phase_micro_usd=0, project_micro_usd=0)
    with pytest.raises(ledger.BudgetRefused) as e2:
        reserve(make_ledger(tmp_path / "b", caps=no_phase))
    assert e2.value.reason == "phase_cap"


def test_a_refusal_leaves_the_file_byte_identical(tmp_path: Path) -> None:
    lg = make_ledger(tmp_path, caps=ledger.Caps(run_micro_usd=200))
    reserve(lg)
    before = (tmp_path / "ledger.jsonl").read_bytes()
    with pytest.raises(ledger.BudgetRefused):
        reserve(lg, case="c2")
    assert (tmp_path / "ledger.jsonl").read_bytes() == before


# --- file format --------------------------------------------------------------------------


def test_reservation_line_is_on_disk_before_reserve_returns(tmp_path: Path) -> None:
    lg = make_ledger(tmp_path / "deep" / "dir")  # the parent directory is created
    rid = reserve(lg)
    (row,) = lines(tmp_path / "deep" / "dir" / "ledger.jsonl")
    assert row["type"] == "reservation"
    assert row["id"] == rid
    assert row["run_id"] == "run-1"
    assert row["phase"] == "M3"
    assert row["suite"] == "classifier"
    assert row["case_id"] == "c1"
    assert row["model"] == HAIKU
    assert row["at"].startswith(FIXED_NOW.strftime("%Y-%m-%dT%H:%M:%S"))
    assert row["input_tokens"] == 1000
    assert row["max_output_tokens"] == 100
    assert row["cost_micro_usd"] == WORST_1000_100
    assert row["price"] == {
        "source_url": "https://platform.claude.com/docs/en/about-claude/pricing",
        "checked": "2026-12-16",
    }


def test_settle_appends_the_usage_line_and_returns_the_actual_cost(tmp_path: Path) -> None:
    lg = make_ledger(tmp_path)
    rid = reserve(lg)
    cost = lg.settle(rid, ledger.Usage(input_tokens=500, output_tokens=10))
    assert cost == 55  # 500*0.10 + 10*0.50
    rows = lines(tmp_path / "ledger.jsonl")
    assert [r["type"] for r in rows] == ["reservation", "usage"]
    usage = rows[1]
    assert usage["id"] == rid
    assert (usage["run_id"], usage["phase"], usage["suite"], usage["case_id"]) == (
        "run-1",
        "M3",
        "classifier",
        "c1",
    )
    assert usage["model"] == HAIKU
    assert usage["input_tokens"] == 500
    assert usage["output_tokens"] == 10
    assert usage["cache_write_tokens"] == 0
    assert usage["cache_read_tokens"] == 0
    assert usage["cost_micro_usd"] == 55
    assert "at" in usage


def test_settle_prices_cache_tokens(tmp_path: Path) -> None:
    lg = make_ledger(tmp_path)
    rid = reserve(lg)
    usage = ledger.Usage(
        input_tokens=10, output_tokens=3, cache_write_tokens=8, cache_read_tokens=100
    )
    assert lg.settle(rid, usage) == 5


def test_settle_twice_or_unknown_id_is_a_value_error(tmp_path: Path) -> None:
    lg = make_ledger(tmp_path)
    rid = reserve(lg)
    lg.settle(rid, ledger.Usage(input_tokens=1, output_tokens=1))
    before = (tmp_path / "ledger.jsonl").read_bytes()
    with pytest.raises(ValueError):  # noqa: PT011
        lg.settle(rid, ledger.Usage(input_tokens=1, output_tokens=1))
    with pytest.raises(ValueError):  # noqa: PT011
        lg.settle("nope", ledger.Usage(input_tokens=1, output_tokens=1))
    assert (tmp_path / "ledger.jsonl").read_bytes() == before


def test_the_file_has_sorted_keys_and_no_floats(tmp_path: Path) -> None:
    lg = make_ledger(tmp_path)
    lg.settle(reserve(lg), ledger.Usage(input_tokens=5, output_tokens=7))
    raw = (tmp_path / "ledger.jsonl").read_text(encoding="utf-8")
    assert raw.endswith("\n")
    for line in raw.splitlines():

        def no_float(s: str) -> Any:
            raise AssertionError(f"float in ledger: {s}")

        obj = json.loads(line, parse_float=no_float)
        assert list(obj) == sorted(obj)
        for key in INT_FIELDS:
            if key in obj:
                assert type(obj[key]) is int, key
                assert re.search(rf'"{key}":\s*-?\d+(?![\d.eE])', line), key
        if "price" in obj:
            assert list(obj["price"]) == sorted(obj["price"])


def test_one_line_per_object_and_append_only(tmp_path: Path) -> None:
    lg = make_ledger(tmp_path)
    reserve(lg)
    first = (tmp_path / "ledger.jsonl").read_bytes()
    reserve(lg, case="c2")
    second = (tmp_path / "ledger.jsonl").read_bytes()
    assert second.startswith(first)
    assert len(second.splitlines()) == 2


# --- totals -------------------------------------------------------------------------------


def test_totals_use_the_usage_cost_when_settled_else_the_worst_case(tmp_path: Path) -> None:
    lg = make_ledger(tmp_path)
    a = reserve(lg)
    reserve(lg, case="c2")  # never settled -> 150 at worst case
    lg.settle(a, ledger.Usage(input_tokens=500, output_tokens=10))  # 55
    assert lg.run_total() == 55 + 150
    assert lg.phase_total() == 55 + 150
    assert lg.project_total() == 55 + 150


def test_totals_per_run_phase_and_project_across_instances(tmp_path: Path) -> None:
    a = make_ledger(tmp_path, run_id="r1", phase="M3")
    b = make_ledger(tmp_path, run_id="r2", phase="M3")
    c = make_ledger(tmp_path, run_id="r3", phase="M4")
    for lg in (a, b, c):
        lg.settle(reserve(lg), ledger.Usage(input_tokens=500, output_tokens=10))
    # a new instance sees the other instances' lines
    assert (a.run_total(), b.run_total(), c.run_total()) == (55, 55, 55)
    assert a.phase_total() == 110
    assert c.phase_total() == 55
    assert a.project_total() == 165
    again = make_ledger(tmp_path, run_id="r1", phase="M3")
    assert again.project_total() == 165
    assert again.run_total() == 55


def test_unsettled_reservation_counts_at_worst_case_for_a_later_run(tmp_path: Path) -> None:
    """Owner decision H: a crash mid-call cannot under-count."""
    crashed = make_ledger(tmp_path, run_id="r1")
    reserve(crashed)  # then the process dies: no usage line
    caps = ledger.Caps(run_micro_usd=BIG, phase_micro_usd=WORST_1000_100, project_micro_usd=BIG)
    later = make_ledger(tmp_path, run_id="r2", caps=caps)
    assert later.phase_total() == WORST_1000_100
    assert later.project_total() == WORST_1000_100
    assert later.run_total() == 0
    with pytest.raises(ledger.BudgetRefused) as e:
        reserve(later)
    assert e.value.reason == "phase_cap"
    proj = ledger.Caps(run_micro_usd=BIG, phase_micro_usd=BIG, project_micro_usd=WORST_1000_100)
    with pytest.raises(ledger.BudgetRefused) as e2:
        reserve(make_ledger(tmp_path, run_id="r3", phase="M4", caps=proj))
    assert e2.value.reason == "project_cap"


def test_a_fresh_instance_can_settle_an_earlier_reservation(tmp_path: Path) -> None:
    first = make_ledger(tmp_path)
    rid = reserve(first)
    second = make_ledger(tmp_path)
    assert second.settle(rid, ledger.Usage(input_tokens=500, output_tokens=10)) == 55
    assert second.project_total() == 55


# --- corrupt file -------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["{not json", "[]", '{"type": "reservation"}', '{"type": "x"}'])
def test_a_corrupt_line_fails_closed_with_its_number(tmp_path: Path, bad: str) -> None:
    seed = make_ledger(tmp_path / "seed")
    reserve(seed)
    good = (tmp_path / "seed" / "ledger.jsonl").read_text(encoding="utf-8")
    path = tmp_path / "ledger.jsonl"
    path.write_text(good + bad + "\n", encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(ValueError, match=r"\b2\b"):
        make_ledger(tmp_path).reserve(
            model=HAIKU, input_tokens=1, max_output_tokens=1, suite="s", case_id="c"
        )
    assert path.read_bytes() == before


def test_a_float_cost_in_the_file_is_corrupt(tmp_path: Path) -> None:
    seed = make_ledger(tmp_path / "seed")
    reserve(seed)
    text = (tmp_path / "seed" / "ledger.jsonl").read_text(encoding="utf-8")
    path = tmp_path / "ledger.jsonl"
    changed = re.sub(r'("cost_micro_usd":\s*150)', r"\1.0", text)
    assert changed != text
    path.write_text(changed, encoding="utf-8")
    with pytest.raises(ValueError):  # noqa: PT011
        make_ledger(tmp_path).project_total()


# --- Usage.from_usage_metadata ------------------------------------------------------------


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        ({"input_tokens": 100, "output_tokens": 20}, (100, 20, 0, 0)),
        (
            {
                "input_tokens": 100,
                "output_tokens": 20,
                "input_token_details": {"cache_read": 30, "cache_creation": 10},
            },
            (60, 20, 10, 30),
        ),
        (
            {"input_tokens": 100, "output_tokens": 20, "input_token_details": {"cache_read": 30}},
            (70, 20, 0, 30),
        ),
        (
            {"input_tokens": 100, "output_tokens": 20, "input_token_details": {}},
            (100, 20, 0, 0),
        ),
        (  # details larger than the input never make it negative
            {
                "input_tokens": 10,
                "output_tokens": 1,
                "input_token_details": {"cache_read": 30, "cache_creation": 10},
            },
            (0, 1, 10, 30),
        ),
    ],
)
def test_usage_from_usage_metadata(
    meta: dict[str, Any], expected: tuple[int, int, int, int]
) -> None:
    u = ledger.Usage.from_usage_metadata(meta)
    assert (u.input_tokens, u.output_tokens, u.cache_write_tokens, u.cache_read_tokens) == expected


# --- Hypothesis ---------------------------------------------------------------------------

op = st.one_of(
    st.tuples(
        st.just("reserve"),
        st.integers(min_value=0, max_value=22_000),
        st.integers(min_value=0, max_value=3_000),
        st.integers(min_value=0, max_value=2),  # which run/phase instance
    ),
    st.tuples(
        st.just("settle"),
        st.integers(min_value=0, max_value=50),  # which pending reservation
        st.integers(min_value=0, max_value=100),  # percent of the reserved input
        st.integers(min_value=0, max_value=100),  # percent of the reserved output
    ),
)


@settings(max_examples=50, deadline=None)
@given(
    ops=st.lists(op, max_size=25),
    caps=st.tuples(
        st.integers(min_value=0, max_value=20_000),
        st.integers(min_value=0, max_value=30_000),
        st.integers(min_value=0, max_value=40_000),
    ),
)
def test_caps_hold_after_every_successful_reserve(
    tmp_path_factory: pytest.TempPathFactory, ops: list[tuple[Any, ...]], caps: tuple[int, ...]
) -> None:
    root = tmp_path_factory.mktemp("ledger")
    cap = ledger.Caps(run_micro_usd=caps[0], phase_micro_usd=caps[1], project_micro_usd=caps[2])
    lgs = [
        make_ledger(root, run_id=f"r{i}", phase="M3" if i < 2 else "M4", caps=cap) for i in range(3)
    ]
    path = root / "ledger.jsonl"
    pending: list[tuple[Any, str, int, int]] = []
    for kind, a, b, c in ops:
        if kind == "reserve":
            lg = lgs[c]
            before = path.read_bytes() if path.exists() else b""
            try:
                rid = lg.reserve(
                    model=HAIKU, input_tokens=a, max_output_tokens=b, suite="s", case_id="c"
                )
            except ledger.BudgetRefused:
                assert (path.read_bytes() if path.exists() else b"") == before
                continue
            pending.append((lg, rid, a, b))
            assert lg.run_total() <= cap.run_micro_usd
            assert lg.phase_total() <= cap.phase_micro_usd[lg.phase]
            assert lg.project_total() <= cap.project_micro_usd
        elif pending:
            lg, rid, tin, tout = pending.pop(a % len(pending))
            lg.settle(
                rid,
                ledger.Usage(input_tokens=tin * b // 100, output_tokens=tout * c // 100),
            )
            assert lg.project_total() <= cap.project_micro_usd


def test_ledger_module_uses_no_float_for_money() -> None:
    src = (REPO / "packages" / "agent" / "src" / "agent" / "llm" / "ledger.py").read_text()
    assert not re.search(r"\bfloat\b", src)


# --- M3 gate round 1 (MAJOR-1): phases are a closed set ------------------------------------

PLAN_PHASES = {
    "M3",
    "M4",
    "M5",
    "M6",
    "M8",
    "M10",
}  # changelog v1.1.5 split: M3, M4, M5/M6, M8 (+ reserve)


def test_known_phases_are_the_planned_phases_with_a_live_budget() -> None:
    assert isinstance(ledger.KNOWN_PHASES, frozenset)
    assert ledger.KNOWN_PHASES == PLAN_PHASES


def test_default_phase_caps_are_per_phase_m5_and_m6_three_dollars_others_one() -> None:
    # owner decision 4, 2026-12-20: M6 cap 3.00 (was the 1.00 placeholder)
    assert dict(ledger.Caps().phase_micro_usd) == PHASE_CAPS
    assert PHASE_CAPS["M5"] == 3_000_000
    assert PHASE_CAPS["M6"] == 3_000_000
    assert {PHASE_CAPS[p] for p in ("M3", "M4")} == {1_000_000}
    assert PHASE_CAPS["M8"] == 1_700_000  # owner 2026-12-24 (1.00 before)


def test_m6_0b_every_cap_is_exactly_as_decided() -> None:
    caps = ledger.Caps()
    assert dict(caps.phase_micro_usd) == {
        "M3": 1_000_000,
        "M4": 1_000_000,
        "M5": 3_000_000,
        "M6": 3_000_000,
        "M8": 1_700_000,
        "M10": 1_000_000,  # owner 2026-12-27
    }
    assert caps.run_micro_usd == 250_000
    assert caps.project_micro_usd == 20_000_000


def test_m6_0b_current_phase_is_m6() -> None:
    assert ledger.CURRENT_PHASE == "M10"
    assert ledger.CURRENT_PHASE in ledger.KNOWN_PHASES


def test_m6_accepts_reservations_past_one_dollar_up_to_three_then_refuses(tmp_path: Path) -> None:
    for i in range(15):  # 15 * 0.20 = 3.00 exactly, one run each (run cap 0.25)
        _fat_reserve(_fat_ledger(tmp_path, "M6", i))
    lg = _fat_ledger(tmp_path, "M6", 99)
    assert lg.phase_total() == 3_000_000
    with pytest.raises(ledger.BudgetRefused) as e:
        _fat_reserve(lg)
    assert e.value.reason == "phase_cap"
    assert len(lines(tmp_path / "ledger.jsonl")) == 15


def test_phase_cap_keys_equal_the_known_phases() -> None:
    assert set(ledger.Caps().phase_micro_usd) == set(ledger.KNOWN_PHASES)


FAT = "fat-model"
FAT_PRICES = f"""\
models:
  {FAT}:
    input_per_mtok_usd: "10"
    output_per_mtok_usd: "50"
    cache_write_per_mtok_usd: "12.5"
    cache_read_per_mtok_usd: "1"
    source_url: https://platform.claude.com/docs/en/about-claude/pricing
    checked: 2026-12-18
"""
FAT_WORST = 200_000  # 20,000 input tokens * 10 USD/MTok, no output


def _fat_ledger(tmp_path: Path, phase: str, run: int) -> Any:
    table = llm("prices").PriceTable.load(write_prices(tmp_path / "p.yaml", FAT_PRICES))
    return ledger.Ledger(tmp_path / "ledger.jsonl", table, phase=phase, run_id=f"r{run}")


def _fat_reserve(lg: Any) -> str:
    return lg.reserve(model=FAT, input_tokens=20_000, max_output_tokens=0, suite="s", case_id="c")


def test_m5_accepts_reservations_past_one_dollar_up_to_three(tmp_path: Path) -> None:
    for i in range(15):  # 15 * 0.20 = 3.00 exactly, one run each (run cap 0.25)
        _fat_reserve(_fat_ledger(tmp_path, "M5", i))
    lg = _fat_ledger(tmp_path, "M5", 99)
    assert lg.phase_total() == 3_000_000
    with pytest.raises(ledger.BudgetRefused) as e:
        _fat_reserve(lg)
    assert e.value.reason == "phase_cap"
    assert len(lines(tmp_path / "ledger.jsonl")) == 15


def test_m4_is_still_refused_above_one_dollar(tmp_path: Path) -> None:
    for i in range(5):
        _fat_reserve(_fat_ledger(tmp_path, "M4", i))
    lg = _fat_ledger(tmp_path, "M4", 99)
    with pytest.raises(ledger.BudgetRefused) as e:
        _fat_reserve(lg)
    assert e.value.reason == "phase_cap"
    assert len(lines(tmp_path / "ledger.jsonl")) == 5


def test_each_phase_is_checked_against_its_own_cap(tmp_path: Path) -> None:
    for i in range(5):  # M4 full at 1.00
        _fat_reserve(_fat_ledger(tmp_path, "M4", i))
    _fat_reserve(_fat_ledger(tmp_path, "M5", 50))  # M5 has its own, empty total
    assert _fat_ledger(tmp_path, "M5", 51).phase_total() == FAT_WORST


class _Tripwire:
    """A path that fails the test on ANY use: construction must not touch the file."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the ledger touched its path ({name}) before refusing the phase")

    def __fspath__(self) -> str:
        raise AssertionError("the ledger touched its path before refusing the phase")


@pytest.mark.parametrize("phase", ["M3b", "m3", "M3 ", "", "M9", "M3\n", "M3b-fresh", "../M3"])
def test_an_unknown_phase_is_refused_at_construction_before_any_file_access(
    tmp_path: Path, phase: str
) -> None:
    table = llm("prices").PriceTable.load(write_prices(tmp_path / "p.yaml"))
    with pytest.raises(ValueError, match="phase"):
        ledger.Ledger(_Tripwire(), table, phase=phase, run_id="r1")
    with pytest.raises(ValueError, match="phase"):
        make_ledger(tmp_path, phase=phase)
    assert not (tmp_path / "ledger.jsonl").exists()


@pytest.mark.parametrize("phase", sorted(PLAN_PHASES))
def test_every_known_phase_can_be_used(tmp_path: Path, phase: str) -> None:
    lg = make_ledger(tmp_path, phase=phase)
    reserve(lg)
    assert lg.phase_total() == WORST_1000_100


@pytest.mark.parametrize("kind", ["reservation", "usage"])
def test_a_line_with_an_unknown_phase_fails_closed_naming_the_line(
    tmp_path: Path, kind: str
) -> None:
    seed = make_ledger(tmp_path / "seed")
    rid = reserve(seed)
    seed.settle(rid, ledger.Usage(input_tokens=1000, output_tokens=10))
    rows = lines(tmp_path / "seed" / "ledger.jsonl")
    target = 0 if kind == "reservation" else 1
    rows[target]["phase"] = "M3b"
    path = tmp_path / "ledger.jsonl"
    path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8")
    before = path.read_bytes()
    lg = make_ledger(tmp_path)
    for call in (
        lg.phase_total,
        lg.project_total,
        lg.run_total,
        lambda: reserve(lg),
    ):
        with pytest.raises(
            ValueError, match=rf"line {target + 1}\b.*phase|phase.*line {target + 1}\b"
        ):
            call()
    assert path.read_bytes() == before


def test_a_hand_edited_phase_cannot_hide_spend(tmp_path: Path) -> None:
    """Moving spent lines to a made-up phase would empty the M3 total; it must fail instead."""
    seed = make_ledger(tmp_path / "seed", caps=ledger.Caps(phase_micro_usd=300))
    reserve(seed, case="a")
    reserve(seed, case="b")
    rows = lines(tmp_path / "seed" / "ledger.jsonl")
    for r in rows:
        r["phase"] = "M3-moved"
    path = tmp_path / "ledger.jsonl"
    path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8")
    with pytest.raises(ValueError):  # noqa: PT011
        reserve(make_ledger(tmp_path, caps=ledger.Caps(phase_micro_usd=300)), case="c")
