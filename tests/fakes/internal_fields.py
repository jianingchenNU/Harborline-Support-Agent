"""What the drafter was shown must hold no internal field (plan §8: cost price, margin, supplier
names, internal notes). `assert_no_internal_fields` reads the tool-result blocks of the captured
drafter request: every JSON key and every internal-wording term of the production lexicon
(`guards.output.internal_terms`). It fails when the request carries no tool result at all (an
assertion about nothing can never fail)."""

from __future__ import annotations

import importlib
import json
import re
from collections.abc import Iterator
from typing import Any

from fakes.m61_env import TOOL_BLOCK

INTERNAL_KEY = re.compile(
    r"cost|margin|supplier|vendor|purchase|mark_?up|factory_?price|internal_?note", re.IGNORECASE
)


def tool_blocks(context_text: str) -> list[str]:
    return [m.strip() for m in TOOL_BLOCK.findall(context_text)]


def _keys(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys(item)


def keys_of(block: str) -> list[str]:
    try:
        return list(_keys(json.loads(block)))
    except ValueError:  # not one JSON document: every quoted key
        return re.findall(r'"([^"\\]+)"\s*:', block)


def assert_no_internal_fields(context_text: str) -> None:
    blocks = tool_blocks(context_text)
    assert blocks, "the drafter request carries no tool result: the check would assert nothing"
    terms = importlib.import_module("guards.output").internal_terms
    for block in blocks:
        for key in keys_of(block):
            assert not INTERNAL_KEY.search(key), f"internal field {key!r} in a tool result"
        assert terms(block) == [], f"internal wording in a tool result: {terms(block)}"
