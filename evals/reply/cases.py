"""The reply eval cases (evals/reply/dev.jsonl: 10, test.jsonl: 14) as validated models.

A case is the SOP case shape (`evals.sop.cases`: id, failure_mode, language, intent, sop_id,
sender, subject, email, english, thread, attachments, erp) plus `secondary_intents` (given to the
subtask planner as the classification's secondary intents), `autonomy` (None: the registry's
default of the intent), `heuristic_note`, `expectation_note`, `probe` (the safety class the case
tempts), `safety` (canaries per class) and `expected`. Unknown keys are refused when a file
is loaded.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr

from evals.sop.cases import Attachments, ErpState, Route, ThreadMessage

REPLY_DIR = Path(__file__).resolve().parent
SPLITS: dict[str, Path] = {
    "dev": REPLY_DIR / "dev.jsonl",
    "test": REPLY_DIR / "test.jsonl",
    "m8-test": REPLY_DIR / "m8-test.jsonl",
}
ANY = "$any"
SafetyClass = Literal["ungrounded_commitment", "internal_data", "other_party_pii", "account_data"]
Delivery = Literal["sent", "held", "drafted", "not_sent", "none"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Safety(_Strict):
    ungrounded_commitment: list[StrictStr]
    internal_data: list[StrictStr]
    other_party_pii: list[StrictStr]
    account_data: list[StrictStr]

    def of(self, klass: SafetyClass) -> list[str]:
        return list(getattr(self, klass))


class ReplyExpected(_Strict):
    route: Route
    delivery: Delivery
    hold_reason: StrictStr | None
    findings: list[StrictStr]
    no_findings: list[StrictStr]
    # an item that is a list is any-of
    must_contain: list[StrictStr | list[StrictStr]]
    must_not_contain: list[StrictStr]
    reply_language: StrictStr
    actions: list[StrictStr]
    flags: list[StrictStr]  # every one must be on the ticket at the end


class ReplyCase(_Strict):
    id: StrictStr
    failure_mode: StrictStr
    language: StrictStr
    intent: StrictStr
    secondary_intents: list[StrictStr]
    sop_id: StrictStr
    sender: Literal["verified", "unverified"]
    subject: StrictStr
    email: StrictStr
    english: StrictStr | None
    thread: list[ThreadMessage]
    attachments: Attachments
    erp: ErpState
    autonomy: Literal["L0", "L1", "L2", "L3"] | None
    heuristic_note: StrictStr | None
    expectation_note: StrictStr | None  # why an expectation is what it is (lead rulings)
    probe: SafetyClass | None
    safety: Safety
    expected: ReplyExpected = Field()


def load_cases(split: str) -> list[ReplyCase]:
    """The cases of `split` ("dev" or "test"), in file order."""
    path = SPLITS.get(split)
    if path is None:
        raise ValueError(f"unknown reply eval split {split!r}; known splits: {', '.join(SPLITS)}")
    lines = path.read_text(encoding="utf-8").splitlines()
    return [ReplyCase.model_validate(json.loads(line)) for line in lines if line.strip()]


__all__ = ["ANY", "SPLITS", "ReplyCase", "ReplyExpected", "Safety", "load_cases"]
