"""The drafter's structured output (m6-plan "Output": "structured paragraphs per subtask, with
citations and declared commitments"). The model answers `DraftOutput` through
`with_structured_output(DraftOutput, method="json_schema")`; code renders the subject and the
signature (`agent.drafting.render`), never the model.

Money in a commitment is integer minor units and an ISO-4217 code (AGENTS.md); a float amount is
refused by the schema.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

MAX_PARAGRAPHS = 12
MAX_TEXT_CHARS = 4000


def storable(value: str) -> str:
    """A model's text must be storable as Postgres text and JSONB: no NUL and no lone surrogate.
    Such an answer does not fit the schema (one repair, then `DraftFailed`, a person), never a
    failed write after the checks (gate 3: the narrowed number check no longer refuses it)."""
    if "\x00" in value:
        raise ValueError("the text contains a NUL character")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("the text contains a lone surrogate") from None
    return value


# M6.5a (owner ruling 1): the reasons a draft hands the ticket to a person. With one, the ticket
# ends `human_review` with that reason and `pool:specialist` is notified (kind `handoff`); only
# then may the reply say that a colleague will follow up.
HANDOFF_REASONS = ("conflicting_records", "missing_data", "needs_specialist")
HandoffReason = Literal["conflicting_records", "missing_data", "needs_specialist"]
HANDOFF_POOL = "specialist"  # a role of `USER_ROLES`; the pool of `human_requested` too
HANDOFF_KIND = "handoff"
# M6.5c (owner ruling 5): a paragraph that declines an internal question; its text is the fixed
# sentence code writes (`agent.drafting.decline`), never the model's.
DECLINE_KINDS = ("internal_data",)
DeclineKind = Literal["internal_data"]


class Paragraph(BaseModel):
    """One paragraph of the reply, for one subtask (its intent), with the context ids it
    rests on (`tool:<id>`, `kb:<chunk_id>`)."""

    model_config = ConfigDict(extra="forbid")

    subtask: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    citations: list[str] = Field(max_length=32)
    decline: DeclineKind | None  # M6.5c: required, nullable

    @field_validator("subtask", "text")
    @classmethod
    def _storable(cls, value: str) -> str:
        return storable(value)

    @field_validator("citations")
    @classmethod
    def _storable_ids(cls, value: list[str]) -> list[str]:
        return [storable(v) for v in value]


class Commitment(BaseModel):
    """What the reply commits us to (a credit note, a refund, a date ...), as the model
    declares it; compared with what code extracts from the rendered body in M6.2b."""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(min_length=1, max_length=64)
    amount_minor: StrictInt | None
    currency: str | None = Field(pattern=r"^[A-Z]{3}$")

    @field_validator("kind")
    @classmethod
    def _storable(cls, value: str) -> str:
        return storable(value)


class DraftOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = Field(pattern=r"^[a-z]{2}$")
    paragraphs: list[Paragraph] = Field(min_length=1, max_length=MAX_PARAGRAPHS)
    commitments: list[Commitment] = Field(max_length=MAX_PARAGRAPHS)
    handoff: HandoffReason | None  # M6.5a: required, nullable (strict json_schema)


Coverage = Literal["answered", "partly", "not_covered"]


class KbDraftOutput(DraftOutput):
    """M6.4 (KB end-to-end dev round 2): the answer of a KB-only draft (`needs_kb`, no tool
    result, no verdict, no executed action) declares how far the retrieved documents answer the
    question. `not_covered` stores no draft (`draft_reply` routes to `human_review` /
    `no_grounding`). Every other draft keeps `DraftOutput`, whose schema is unchanged."""

    model_config = ConfigDict(extra="forbid")

    coverage: Coverage


__all__ = [
    "DECLINE_KINDS",
    "HANDOFF_KIND",
    "HANDOFF_POOL",
    "HANDOFF_REASONS",
    "Commitment",
    "Coverage",
    "DeclineKind",
    "DraftOutput",
    "HandoffReason",
    "KbDraftOutput",
    "Paragraph",
]
