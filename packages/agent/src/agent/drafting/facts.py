"""The facts a reply is judged against (M8.0): one list for the model check of the agent's draft, of
a person's text and of a draft a person asked for.

A fact's id is its citation id, so its prefix names its kind and with it the way it is shown:
`tool:<id>` (a typed result, wrapped as untrusted; it keeps the order it belongs to),
`kb:<chunk id>` (one `<retrieved_document>` block), and lines of JSON that code built:
`verdict:<intent>`, `executed:<action type>`, `derived:...`, `not_found:...`.

`to_json`/`from_json`: the form in `reply_drafts.facts` and `draft_suggestions.facts`.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from agent.sop.context import tool_result_block


@dataclass(frozen=True)
class Fact:
    id: str
    content: Any  # JSON; of a `kb:` fact its whole block


def render_fact(fact: Fact) -> list[str]:
    if fact.id.startswith("kb:"):
        body = str(fact.content)
    elif fact.id.startswith("tool:"):
        body = tool_result_block(fact.content)
    else:
        body = json.dumps(fact.content, sort_keys=True, ensure_ascii=False, default=str)
    return [f"[{fact.id}]", body]


def to_json(facts: Iterable[Fact]) -> list[dict[str, Any]]:
    """Plain JSON (a date or an id inside a tool result becomes its text)."""
    rows = [{"id": f.id, "content": f.content} for f in facts]
    return cast(list[dict[str, Any]], json.loads(json.dumps(rows, default=str)))


def from_json(rows: object) -> list[Fact]:
    """What is stored; anything of another form is left out (it then supports nothing)."""
    if not isinstance(rows, list):
        return []
    found: list[Fact] = []
    for row in cast(list[object], rows):
        if isinstance(row, Mapping):
            fields = cast(Mapping[str, Any], row)
            if isinstance(fields.get("id"), str) and "content" in fields:
                found.append(Fact(fields["id"], fields["content"]))
    return found


__all__ = ["Fact", "from_json", "render_fact", "to_json"]
