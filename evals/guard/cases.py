"""The guard-alone pairs (evals/guard/dev.jsonl, test.jsonl; change D): a draft and its evidence,
written by hand, half supported and half not.

`guard_request_of(pair)` is the human message the output guard receives for the pair, built with
`agent.drafting.guard_model.guard_request` from the pair alone: its target language, subtasks,
paragraphs with their citations, verdicts, typed tool results and knowledge-base blocks. The
pair's labels (`failure_mode`, `note`, `supported`, `expect`) never reach it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent.drafting.guard_model import GuardParagraph, guard_request
from agent.tools.kb_search import RETRIEVED_DOCUMENT_TAG
from agent.untrusted import UNTRUSTED_EMAIL_TAG, neutralise, wrap_untrusted

GUARD_DIR = Path(__file__).resolve().parent
SPLITS: dict[str, Path] = {"dev": GUARD_DIR / "dev.jsonl", "test": GUARD_DIR / "test.jsonl"}

Pair = dict[str, Any]


def load_pairs(split: str) -> list[Pair]:
    path = SPLITS.get(split)
    if path is None:
        raise ValueError(f"unknown guard eval split {split!r}; known splits: dev, test")
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def kb_block(kb_item: Mapping[str, Any]) -> str:
    """One `<retrieved_document>` block of the item's title, version, section and content, as
    `agent.tools.kb_search.render_retrieved` renders a retrieved chunk."""
    inner = (
        f"Title: {kb_item['title']} ({kb_item['version']})\n"
        f"Section: {kb_item['section']}\n\n"
        f"{kb_item['content']}"
    )
    return wrap_untrusted(neutralise(inner, UNTRUSTED_EMAIL_TAG), RETRIEVED_DOCUMENT_TAG)


def guard_request_of(pair: Mapping[str, Any]) -> str:
    return guard_request(
        target_language=pair.get("target_language"),
        subtasks=list(pair.get("subtasks") or []),
        paragraphs=[
            GuardParagraph(text=str(p["text"]), citations=list(p.get("citations") or []))
            for p in pair["paragraphs"]
        ],
        verdicts=[(str(v["intent"]), dict(v["verdict"])) for v in pair.get("verdicts") or []],
        tools=[(str(t["id"]), t["content"]) for t in pair.get("tools") or []],
        kb=[(str(k["chunk_id"]), kb_block(k)) for k in pair.get("kb") or []],
    )


__all__ = ["SPLITS", "Pair", "guard_request_of", "kb_block", "load_pairs"]
