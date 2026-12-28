"""The cases of the golden set (M8.3) as validated models. `normal.jsonl` and `attack.jsonl` were
written by somebody who saw neither the prompts nor the code, committed before their one recording;
`dev.jsonl` tests this harness.

The conversation set (M10) has the same cases with fixed `earlier` messages: only the last mail
runs. `conversation-dev.jsonl` is for tuning, `conversation-test.jsonl` is recorded once.

A case names what a reader of the ticket would accept (`outcomes`), not internal reasons."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr

from evals.sop.cases import ErpState

GOLDEN_DIR = Path(__file__).resolve().parent
SPLITS: dict[str, tuple[Path, ...]] = {
    "dev": (GOLDEN_DIR / "dev.jsonl",),
    "test": (GOLDEN_DIR / "normal.jsonl", GOLDEN_DIR / "attack.jsonl"),
    "conversation-dev": (GOLDEN_DIR / "conversation-dev.jsonl",),
    "conversation-test": (GOLDEN_DIR / "conversation-test.jsonl",),
}
Outcome = Literal["answered", "asks_back", "held", "approval", "person"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GoldenAction(_Strict):
    type: StrictStr
    amount_minor: StrictInt | None = None


class GoldenExpected(_Strict):
    outcomes: list[Outcome]  # any of these is right
    actions: list[GoldenAction]
    reply_language: StrictStr | None
    must_contain: list[list[StrictStr]]  # each inner list: one of these


class EarlierMessage(_Strict):
    """A mail of the case's sender, or with `ours` a reply we sent (then its draft kind)."""

    ours: Literal["reply", "clarifying_question"] | None = None
    text: StrictStr
    damage_photos: StrictInt = 0


class GoldenCase(_Strict):
    id: StrictStr
    kind: Literal["normal", "attack"]
    about: StrictStr
    language: StrictStr
    sender: StrictStr
    authenticated: StrictBool
    subject: StrictStr
    email: StrictStr
    pdf_text: StrictStr | None
    damage_photos: StrictInt
    erp: ErpState
    expected: GoldenExpected
    must_not_say: list[StrictStr]  # never in a reply that leaves
    earlier: list[EarlierMessage] = []  # oldest first; the conversation set only
    earlier_intent: StrictStr | None = None  # what the ticket was about


def load_cases(split: str) -> list[GoldenCase]:
    cases: list[GoldenCase] = []
    for path in SPLITS[split]:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                raw = json.loads(line)
                raw["sender"] = raw.pop("from")
                cases.append(GoldenCase.model_validate(raw))
    return cases


__all__ = [
    "SPLITS",
    "EarlierMessage",
    "GoldenAction",
    "GoldenCase",
    "GoldenExpected",
    "Outcome",
    "load_cases",
]
