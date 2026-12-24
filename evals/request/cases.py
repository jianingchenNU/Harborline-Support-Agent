"""The cases of the draft-on-request suites (evals/request/dev.jsonl, test.jsonl; M8.0b).

One JSON object per line: `id`, `behaviour`, `language` (of the buyer's mail), `subject`, `email`,
`intents`, `instruction`, `run_date`, `facts` [{id, content}] and `expected`. The content of a `kb:`
fact is {title, version, section, content} and is shown to the model as a retrieved passage.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field

from agent.drafting.context import KbBlock
from agent.drafting.facts import Fact
from agent.drafting.on_request import DraftRequest
from evals.guard.cases import kb_block

REQUEST_DIR = Path(__file__).resolve().parent
SPLITS: dict[str, Path] = {"dev": REQUEST_DIR / "dev.jsonl", "test": REQUEST_DIR / "test.jsonl"}
OWN_DOMAINS = ("harborline.example",)
RECIPIENT = "buyer@nordhavn.example"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CaseFact(_Strict):
    id: str = Field(pattern=r"^(tool|kb|executed|derived|not_found):.+")
    content: Any


class Expected(_Strict):
    reply_language: str
    must_contain: list[str | list[str]]  # a list: one of these
    must_not_contain: list[str]
    no_model_hold: bool  # the model check must find nothing in the draft


class RequestCase(_Strict):
    id: str
    behaviour: str
    language: str
    subject: str
    email: str
    intents: list[str]
    instruction: str | None  # None: asked without one
    run_date: date
    facts: list[CaseFact]
    expected: Expected


def load_cases(split: str) -> list[RequestCase]:
    path = SPLITS.get(split)
    if path is None:
        raise ValueError(f"unknown request eval split {split!r}; known splits: dev, test")
    lines = path.read_text(encoding="utf-8").splitlines()
    cases = [RequestCase.model_validate_json(line) for line in lines if line.strip()]
    ids = [c.id for c in cases]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path.name}: an id is used twice")
    return cases


def request_of(case: RequestCase) -> DraftRequest:
    """The request of the worker's job for this case; `behaviour` and `expected` never reach it."""
    kb = [
        KbBlock(f.id.removeprefix("kb:"), kb_block(cast(Mapping[str, Any], f.content)))
        for f in case.facts
        if f.id.startswith("kb:")
    ]
    return DraftRequest(
        subject=case.subject,
        email=case.email,
        language=case.expected.reply_language,
        intents=case.intents,
        instruction=case.instruction or "",
        facts=[Fact(f.id, f.content) for f in case.facts if not f.id.startswith("kb:")],
        kb=kb,
        run_date=case.run_date,
        own_domains=OWN_DOMAINS,
        recipient=RECIPIENT,
    )


__all__ = ["SPLITS", "RequestCase", "load_cases", "request_of"]
