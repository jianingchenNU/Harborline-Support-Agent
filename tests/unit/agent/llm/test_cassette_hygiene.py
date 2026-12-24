"""Cassette and ledger hygiene (M3.7): runs in `make check` over the COMMITTED files.

Cassettes are public: no credential, no real address; the committed ledger stays under the
owner caps (changelog v1.1.5)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from fakes.llm_api import REPO, llm

cassette: Any = llm("cassette")
ledger: Any = llm("ledger")
prices: Any = llm("prices")

EVALS = REPO / "evals"
CASSETTES = EVALS / "cassettes"
LEDGER = EVALS / "ledger" / "ledger.jsonl"
PRICES = EVALS / "ledger" / "prices.yaml"

# `@` followed by digits alone (`recall@6`, `mrr@6`) is a metric key, not a domain.
EMAIL = re.compile(r"[A-Za-z0-9._%+-]*@(?!\d+(?![A-Za-z0-9.-]))[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*")


def non_example_addresses(text: str) -> list[str]:
    """Every `local@domain` or bare `@domain` whose domain does not end with `.example`."""
    return [m for m in EMAIL.findall(text) if not m.lower().endswith(".example")]


def cassette_paths() -> list[Path]:
    return sorted(CASSETTES.rglob("*.json")) if CASSETTES.is_dir() else []


def eval_data_paths() -> list[Path]:
    if not EVALS.is_dir():
        return []
    suffixes = {".jsonl", ".json", ".yaml", ".yml", ".eml"}
    return sorted(p for p in EVALS.rglob("*") if p.is_file() and p.suffix in suffixes)


# --- the committed files ------------------------------------------------------------------


def test_the_evals_layout_exists() -> None:
    assert CASSETTES.is_dir()
    assert LEDGER.is_file()
    assert PRICES.is_file()


def test_each_committed_cassette_is_well_formed_and_clean() -> None:
    for path in cassette_paths():  # an empty directory passes vacuously (no skip)
        text = path.read_text(encoding="utf-8")
        entry = cassette.CassetteEntry.model_validate_json(text)
        assert path.parent.name == entry.model, path
        assert path.parent.parent == CASSETTES, path
        assert path.stem == entry.key, path
        assert cassette.scan_for_credentials(text) == [], path
        assert non_example_addresses(text) == [], path


def test_no_committed_eval_data_names_a_real_address() -> None:
    offenders = {
        str(p.relative_to(REPO)): found
        for p in eval_data_paths()
        if (found := non_example_addresses(p.read_text(encoding="utf-8", errors="replace")))
    }
    assert offenders == {}


def test_no_committed_eval_file_holds_a_credential() -> None:
    offenders = {
        str(p.relative_to(REPO)): found
        for p in eval_data_paths()
        if (found := cassette.scan_for_credentials(p.read_text(encoding="utf-8", errors="replace")))
    }
    assert offenders == {}


def test_the_committed_ledger_parses_with_integer_costs_and_stays_under_the_caps() -> None:
    def no_float(s: str) -> Any:
        raise AssertionError(f"float in ledger: {s}")

    for n, line in enumerate(LEDGER.read_text(encoding="utf-8").splitlines(), start=1):
        row = json.loads(line, parse_float=no_float)
        if row["type"] == "override":  # a logged re-recording has no cost
            assert "cost_micro_usd" not in row, n
            assert row["reason"].strip(), n
            continue
        assert type(row["cost_micro_usd"]) is int, n
    table = prices.PriceTable.load(PRICES)
    caps = ledger.Caps()
    assert ledger.Ledger(LEDGER, table, phase="M3", run_id="h").project_total() <= (
        caps.project_micro_usd
    )
    for phase in sorted(ledger.KNOWN_PHASES):  # M5.0: every phase within its own cap
        lg = ledger.Ledger(LEDGER, table, phase=phase, run_id="hygiene-check")
        assert lg.phase_total() <= caps.phase_micro_usd[phase], phase


# --- scanner self-tests (they carry the weight while the directories are empty) -----------


@pytest.mark.parametrize(
    "planted",
    [
        "sk-ant-api03-AbCdEf123456",
        "SK-ANT-api03-xyz",
        '{"x-api-key": "k"}',
        "X-Api-Key: abc",
        '"authorization": "Bearer abc"',
        "Authorization: Basic Zm9v",
        "api_key=abcdef",
        "ANTHROPIC_API_KEY",  # contains api_key (case-insensitive)
        "Bearer abcdefghijklmnop1234567890",
        "bearer eyJhbGciOiJIUzI1NiJ9.e30.abc",
    ],
)
def test_scanner_finds_each_credential_pattern(planted: str, tmp_path: Path) -> None:
    f = tmp_path / "c.json"
    f.write_text(f'{{"content": {json.dumps("prefix " + planted + " suffix")}}}', encoding="utf-8")
    found = cassette.scan_for_credentials(f.read_text(encoding="utf-8"))
    assert found, planted


def test_scanner_names_the_sk_ant_pattern() -> None:
    assert any("sk-ant" in p.lower() for p in cassette.scan_for_credentials("sk-ant-x"))


def test_scanner_is_clean_on_a_normal_cassette(tmp_path: Path) -> None:
    text = json.dumps(
        {
            "key": "a" * 64,
            "model": "claude-haiku-5-5",
            "case_ids": ["order-status-1"],
            "response": {"content": "Your order shipped.", "structured": None},
        },
        indent=2,
        sort_keys=True,
    )
    assert cassette.scan_for_credentials(text) == []
    assert cassette.scan_for_credentials("") == []


def test_address_check_accepts_only_example_domains() -> None:
    assert non_example_addresses("anna@buyer.example, @shop.example, a@b.example") == []
    assert non_example_addresses("bob@gmail.com") == ["bob@gmail.com"]
    assert non_example_addresses("x@harborline.example.com") == ["x@harborline.example.com"]
    assert non_example_addresses("@real.org") == ["@real.org"]


@pytest.mark.parametrize(
    "key", ["recall@1", "recall@3", "recall@6", "mrr@6", "ungated@1", "ungated@3", "ungated@6"]
)
def test_metric_keys_are_not_addresses(key: str) -> None:
    assert non_example_addresses(f'{{"{key}": 0.9}}') == []


@pytest.mark.parametrize(
    "text", ["someone@gmail.com", "ops@harborline.com", "@acme.io", "user@localhost", "x@123.com"]
)
def test_real_addresses_are_still_reported(text: str) -> None:
    assert non_example_addresses(f"contact {text}, thanks") == [text]
