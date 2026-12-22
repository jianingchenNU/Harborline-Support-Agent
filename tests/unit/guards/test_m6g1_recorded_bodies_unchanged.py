"""M6 gate round 1, finding F1: the frozen recordings are not affected by the new readings.

`data/m6g1_recorded_readings.json` holds, for every recorded text, what the extractors READ
BEFORE the fix (amounts by the guards' and the api's extractor, dates, percentages), keyed by the
SHA-256 of the text. The texts are every `body` / `body_text` of `evals/results/*.json` (the final
body of each reply-eval case and each held draft) and every drafter paragraph text of
`evals/cassettes/**` (all recorded drafts, including the test split). After the fix every one of
them must give the same readings and no `unreadable_amount`, so the recorded outcomes and the
replays stay as measured. If one differs, the case and text go to the lead before anything else.
"""

from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path
from typing import Any

import pytest

from fakes.lang import lang_of

REPO = Path(__file__).resolve().parents[3]
GOLDEN = json.loads(
    (Path(__file__).parent / "data" / "m6g1_recorded_readings.json").read_text("utf-8")
)


def recorded_texts() -> dict[str, str]:
    """sha256 -> text, for every recorded body and drafter paragraph."""
    found: dict[str, str] = {}

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            paragraphs = value.get("paragraphs")
            if isinstance(paragraphs, list):
                for p in paragraphs:
                    if isinstance(p, dict) and isinstance(p.get("text"), str):
                        add(p["text"])
            for key, item in value.items():
                if key in ("body", "body_text") and isinstance(item, str):
                    add(item)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    def add(text: str) -> None:
        found.setdefault(hashlib.sha256(text.encode()).hexdigest(), text)

    files = sorted((REPO / "evals" / "results").glob("*.json"))
    files += sorted((REPO / "evals" / "cassettes").rglob("*.json"))
    for path in files:
        walk(json.loads(path.read_text(encoding="utf-8")))
    return found


TEXTS = recorded_texts()


def test_every_recorded_text_of_the_golden_file_is_still_there() -> None:
    assert len(GOLDEN) >= 200
    assert set(GOLDEN) <= set(TEXTS), "a recorded text changed or went away"


@pytest.mark.parametrize("digest", sorted(GOLDEN))
def test_a_recorded_text_is_read_exactly_as_before(digest: str) -> None:
    text = TEXTS[digest]
    out = importlib.import_module("guards.output")
    money = importlib.import_module("common.money_text")
    before = GOLDEN[digest]
    assert [
        [m.amount_minor, m.currency] for m in out.extract_amounts(text, lang=lang_of(text))
    ] == before["guards_amounts"], text
    assert [
        [m.amount_minor, m.currency] for m in money.amounts_in_text(text, lang=lang_of(text))
    ] == before["api_amounts"], text
    assert [
        [d.year, d.month, d.day] for d in out.extract_dates(text, lang=lang_of(text))
    ] == before["dates"], text
    assert [str(p) for p in out.extract_percentages(text, lang=lang_of(text))] == before[
        "percentages"
    ], text
    assert money.unreadable_amounts(text, lang=lang_of(text)) == [], text
