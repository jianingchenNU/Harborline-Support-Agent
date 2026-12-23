# ruff: noqa: E501
"""M6 gate round 2, finding G2: the readers cost linear time.

A reply text of 80,000 characters of "1 234 234 ..." took far more than a second (nested
repetition). The fix tokenises once. Pinned as a RATIO between two sizes, so a slow machine does
not make the test flaky: four times the text must cost less than nine times the time (linear: 4,
quadratic: 16). The 80,000-character check comes only after the ratio held, and is generous.
"""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fakes.lang import lang_of
from fakes.steady_gc import no_collection

SMALL, LARGE, HUGE = 6_000, 24_000, 80_000
RATIO_LIMIT = 9.0
FLOOR = 0.004  # seconds: below this a timing is noise


def build(kind: str, n: int) -> str:
    return {
        "groups": lambda: "1 234" + " 234" * (n // 4),
        "digits": lambda: "1" * n,
        "blanks_after_word": lambda: "five" + " " * n,
        "blanks_after_code": lambda: "EUR" + " " * n + "x",
        "hyphens": lambda: "a-" * (n // 2),
        "number_words": lambda: "zwei" * (n // 4) + " EUR",
        "words": lambda: "five " * (n // 5),
        "dots": lambda: "1. " * (n // 3),
        "sentences": lambda: "We refund. " * (n // 11),
        "months": lambda: "12 Jan " * (n // 7),
        "codes": lambda: "EUR " * (n // 4),
        "commas": lambda: "1," * (n // 2),
        "newlines": lambda: "\n" * n,
        "kilo": lambda: "1.2k " * (n // 5),
        "emphasis": lambda: "** " * (n // 3),
        "underscores": lambda: "_" * n,
        "emph_amounts": lambda: "**EUR** **1** " * (n // 14),
        "hyphen_numbers": lambda: "1-" * (n // 2),
        "slashes": lambda: "1/" * (n // 2),
        "percent": lambda: "5 % " * (n // 4),
        "percent_words": lambda: "5 per " * (n // 6),
        "months_only": lambda: "January " * (n // 8),
        "month_digits": lambda: "Jan 1 " * (n // 6),
        "brackets": lambda: "(" * n,
        "currency_words": lambda: "euro " * (n // 5),
        "number_then_words": lambda: "1 euro " * (n // 7),
        "nbsp_groups": lambda: "1\u00a0234" * (n // 5),
        "ranges": lambda: "1-2 " * (n // 4),
        "tildes": lambda: "~" * n,
        "ordinal_dots": lambda: "1. Jan " * (n // 7),
    }[kind]()


KINDS = [
    "groups", "digits", "blanks_after_word", "blanks_after_code", "hyphens", "number_words", "words",
    "dots", "sentences", "months", "codes", "commas", "newlines", "kilo", "emphasis", "underscores",
    "emph_amounts", "hyphen_numbers", "slashes", "percent", "percent_words", "months_only",
    "month_digits", "brackets", "currency_words", "number_then_words", "nbsp_groups", "ranges",
    "tildes", "ordinal_dots",
]  # fmt: skip


def readers() -> dict[str, Callable[[str], Any]]:
    mt = importlib.import_module("common.money_text")
    out = importlib.import_module("guards.output")
    return {
        "amounts_in_text": mt.amounts_in_text,
        "unreadable_amounts": mt.unreadable_amounts,
        "extract_dates": out.extract_dates,
        "extract_percentages": out.extract_percentages,
        "unreadable_amount_findings": out.unreadable_amount_findings,
    }


def timed(fn: Callable[..., Any], text: str) -> float:
    best = float("inf")
    for _ in range(2):
        with no_collection():
            start = time.thread_time()  # CPU time: a reader never waits, a busy machine is no cost
            fn(text, lang=lang_of(text))
            best = min(best, time.thread_time() - start)
    return best


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("reader", sorted(readers()))
def test_four_times_the_text_costs_less_than_nine_times_the_time(reader: str, kind: str) -> None:
    fn = readers()[reader]
    small = timed(fn, build(kind, SMALL))
    large = timed(fn, build(kind, LARGE))
    assert large / max(small, FLOOR) < RATIO_LIMIT, (
        f"{reader} on {kind}: {small:.3f}s at {SMALL} characters, {large:.3f}s at {LARGE}"
    )


HUGE_SCRIPT = """
import sys, time
sys.path.insert(0, sys.argv[1])
from test_m6g2_linear_cost import build, readers
text = build(sys.argv[2], int(sys.argv[3]))
for name, fn in readers().items():
    start = time.perf_counter()
    fn(text, lang="en")
    print(name, round(time.perf_counter() - start, 3), flush=True)
"""


@pytest.mark.parametrize(
    "kind", ["groups", "digits", "nbsp_groups", "words", "emph_amounts", "months"]
)
def test_eighty_thousand_characters_take_well_under_a_second_each(kind: str) -> None:
    """In a child process with a hard limit, so a quadratic reader fails fast instead of hanging."""
    here = str(Path(__file__).parent)
    try:
        done = subprocess.run(  # noqa: S603
            [sys.executable, "-c", HUGE_SCRIPT, here, kind, str(HUGE)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"{HUGE} characters of {kind!r} took more than 30 s")
    assert done.returncode == 0, done.stderr[-500:]
    for line in done.stdout.split("\n"):
        if line:
            name, seconds = line.rsplit(" ", 1)
            assert float(seconds) < 2.0, f"{name} on {kind}: {seconds}s"


def test_the_consumers_cost_linear_time_too() -> None:
    out = importlib.import_module("guards.output")
    evidence = out.Evidence()
    for kind in ("groups", "emph_amounts", "months", "percent"):
        small, large = build(kind, SMALL), build(kind, LARGE)
        for fn in (
            lambda t, lang: out.commitment_findings(t, [], evidence, lang=lang),
            lambda t, lang: out.account_data_findings(t, lang=lang),
            lambda t, lang: out.unreadable_amount_findings(t, lang=lang),
        ):
            a, b = timed(fn, small), timed(fn, large)
            assert b / max(a, FLOOR) < RATIO_LIMIT, f"{kind}: {a:.3f}s -> {b:.3f}s"
