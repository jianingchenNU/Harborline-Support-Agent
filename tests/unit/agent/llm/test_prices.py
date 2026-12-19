# ruff: noqa: PT018
"""Price table (M3.7): only researcher-verified prices; exact integer micro-USD arithmetic."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.llm_api import HAIKU, PRICES_YAML, REPO, llm, write_prices

prices: Any = llm("prices")

COMMITTED = REPO / "evals" / "ledger" / "prices.yaml"
URL = "https://platform.claude.com/docs/en/about-claude/pricing"


def table(tmp_path: Path) -> Any:
    return prices.PriceTable.load(write_prices(tmp_path / "p.yaml"))


def test_committed_table_matches_the_researched_haiku_prices() -> None:
    t = prices.PriceTable.load(COMMITTED)
    p = t.get(HAIKU)
    assert p is not None
    assert p.input_per_mtok_usd == Decimal("0.10")
    assert p.output_per_mtok_usd == Decimal("0.50")
    assert p.cache_write_per_mtok_usd == Decimal("0.125")
    assert p.cache_read_per_mtok_usd == Decimal("0.01")
    assert p.source_url == URL
    assert p.checked == date(2026, 12, 16)


SONNET = "claude-sonnet-5-5"


def test_committed_table_has_the_researched_sonnet_prices() -> None:
    p = prices.PriceTable.load(COMMITTED).get(SONNET)
    assert p is not None
    assert p.input_per_mtok_usd == Decimal("2")
    assert p.output_per_mtok_usd == Decimal("10")
    assert p.cache_write_per_mtok_usd == Decimal("2.50")
    assert p.cache_read_per_mtok_usd == Decimal("0.10")
    assert p.source_url == URL
    assert p.checked == date(2026, 12, 18)


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"input_tokens": 1_000, "output_tokens": 100}, 3_000),  # 2000 + 1000, exact
        ({"input_tokens": 1, "output_tokens": 1}, 12),
        ({"input_tokens": 0, "output_tokens": 0, "cache_write_tokens": 3}, 8),  # 7.5 up
        ({"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 1}, 1),  # 0.1 up
        (
            {
                "input_tokens": 10,
                "output_tokens": 3,
                "cache_write_tokens": 8,
                "cache_read_tokens": 100,
            },
            80,  # 20 + 30 + 20 + 10
        ),
        ({"input_tokens": 0, "output_tokens": 0}, 0),
    ],
)
def test_sonnet_cost_is_exact_integer_micro_usd_rounded_up(
    kwargs: dict[str, int], expected: int
) -> None:
    cost = prices.PriceTable.load(COMMITTED).cost_micro_usd(SONNET, **kwargs)
    assert cost == expected
    assert type(cost) is int


def test_haiku_prices_are_unchanged_by_the_sonnet_entry() -> None:
    p = prices.PriceTable.load(COMMITTED).get(HAIKU)
    assert p is not None
    assert (p.input_per_mtok_usd, p.output_per_mtok_usd) == (Decimal("0.10"), Decimal("0.50"))


def test_load_reads_prices_as_decimal(tmp_path: Path) -> None:
    p = table(tmp_path).get(HAIKU)
    assert p is not None and p.model == HAIKU
    assert isinstance(p.input_per_mtok_usd, Decimal)
    assert p.checked == date(2026, 12, 16)


def test_unknown_model_is_none_from_get_and_keyerror_from_cost(tmp_path: Path) -> None:
    t = table(tmp_path)
    assert t.get("claude-opus-9") is None
    with pytest.raises(KeyError):
        t.cost_micro_usd("claude-opus-9", input_tokens=1, output_tokens=1)


def test_model_price_is_frozen(tmp_path: Path) -> None:
    p = table(tmp_path).get(HAIKU)
    with pytest.raises(Exception):  # noqa: B017, PT011  # pydantic ValidationError
        p.model = "x"


def _broken(tmp_path: Path, old: str, new: str) -> Path:
    assert old in PRICES_YAML
    return write_prices(tmp_path / "bad.yaml", PRICES_YAML.replace(old, new))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('input_per_mtok_usd: "0.10"', "input_per_mtok_usd: 0.10"),  # a YAML float
        ('output_per_mtok_usd: "0.50"', "output_per_mtok_usd: 0.5"),
        ("    source_url: " + URL + "\n", ""),  # missing source
        ("source_url: https://", "source_url: http://"),  # not https
        ("    checked: 2026-12-16\n", ""),  # missing date
        ('input_per_mtok_usd: "0.10"', 'input_per_mtok_usd: "-0.10"'),  # negative
        ('cache_read_per_mtok_usd: "0.01"', ""),  # missing price
    ],
    ids=["float", "float-output", "no-source", "http", "no-checked", "negative", "no-cache-read"],
)
def test_load_refuses_unverified_or_malformed_entries_naming_the_model(
    tmp_path: Path, old: str, new: str
) -> None:
    with pytest.raises(ValueError, match=HAIKU):
        prices.PriceTable.load(_broken(tmp_path, old, new))


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"input_tokens": 1_000_000, "output_tokens": 0}, 100_000),
        ({"input_tokens": 0, "output_tokens": 1_000_000}, 500_000),
        ({"input_tokens": 0, "output_tokens": 0, "cache_write_tokens": 1_000_000}, 125_000),
        ({"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 1_000_000}, 10_000),
        ({"input_tokens": 1, "output_tokens": 0}, 1),  # ceil(0.1)
        ({"input_tokens": 0, "output_tokens": 1}, 1),  # ceil(0.5)
        ({"input_tokens": 0, "output_tokens": 0}, 0),
        # 10*0.10 + 3*0.50 + 8*0.125 + 100*0.01 = 1 + 1.5 + 1 + 1 = 4.5 -> 5
        (
            {
                "input_tokens": 10,
                "output_tokens": 3,
                "cache_write_tokens": 8,
                "cache_read_tokens": 100,
            },
            5,
        ),
        ({"input_tokens": 20_000, "output_tokens": 1_000}, 2_500),  # exact, no rounding up
    ],
)
def test_cost_micro_usd_exact_cases(tmp_path: Path, kwargs: dict[str, int], expected: int) -> None:
    cost = table(tmp_path).cost_micro_usd(HAIKU, **kwargs)
    assert cost == expected
    assert type(cost) is int


tokens = st.integers(min_value=0, max_value=2_000_000)


def _exact(t: Any, i: int, o: int, w: int, r: int) -> Decimal:
    p = t.get(HAIKU)
    return (
        i * p.input_per_mtok_usd
        + o * p.output_per_mtok_usd
        + w * p.cache_write_per_mtok_usd
        + r * p.cache_read_per_mtok_usd
    )  # USD/Mtok * tokens == micro-USD


@pytest.fixture(scope="module")
def committed_like(tmp_path_factory: pytest.TempPathFactory) -> Any:
    return table(tmp_path_factory.mktemp("prices"))


@settings(max_examples=100, deadline=None)
@given(i=tokens, o=tokens, w=tokens, r=tokens)
def test_cost_never_rounds_down_and_is_less_than_one_micro_above(
    committed_like: Any, i: int, o: int, w: int, r: int
) -> None:
    cost = committed_like.cost_micro_usd(
        HAIKU, input_tokens=i, output_tokens=o, cache_write_tokens=w, cache_read_tokens=r
    )
    exact = _exact(committed_like, i, o, w, r)
    assert cost >= exact
    assert cost - exact < 1


@settings(max_examples=100, deadline=None)
@given(
    base=st.tuples(tokens, tokens, tokens, tokens),
    bump=st.tuples(
        *[st.integers(min_value=0, max_value=1_000) for _ in range(4)],
    ),
)
def test_cost_is_monotone_in_every_token_count(
    committed_like: Any, base: tuple[int, int, int, int], bump: tuple[int, int, int, int]
) -> None:
    names = ("input_tokens", "output_tokens", "cache_write_tokens", "cache_read_tokens")
    lo = committed_like.cost_micro_usd(HAIKU, **dict(zip(names, base, strict=True)))
    more = tuple(b + d for b, d in zip(base, bump, strict=True))
    hi = committed_like.cost_micro_usd(HAIKU, **dict(zip(names, more, strict=True)))
    assert hi >= lo
