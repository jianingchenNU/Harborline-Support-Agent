"""The drafter's structured output (m6-plan "Output": "structured paragraphs per subtask, with
citations and declared commitments"). The model answers `DraftOutput` through
`with_structured_output(DraftOutput, method="json_schema")`; code renders the subject and the
signature (`agent.drafting.render`), never the model.

Money in a commitment is integer minor units and an ISO-4217 code (AGENTS.md); a float amount is
refused by the schema.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, StrictInt

MAX_PARAGRAPHS = 12
MAX_TEXT_CHARS = 4000


class Paragraph(BaseModel):
    """One paragraph of the reply, for one subtask (its intent), with the context ids it
    rests on (`tool:<id>`, `kb:<chunk_id>`)."""

    model_config = ConfigDict(extra="forbid")

    subtask: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    citations: list[str] = Field(max_length=32)


class Commitment(BaseModel):
    """What the reply commits us to (a credit note, a refund, a date ...), as the model
    declares it; compared with what code extracts from the rendered body in M6.2b."""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(min_length=1, max_length=64)
    amount_minor: StrictInt | None
    currency: str | None = Field(pattern=r"^[A-Z]{3}$")


class DraftOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = Field(pattern=r"^[a-z]{2}$")
    paragraphs: list[Paragraph] = Field(min_length=1, max_length=MAX_PARAGRAPHS)
    commitments: list[Commitment] = Field(max_length=MAX_PARAGRAPHS)


__all__ = ["Commitment", "DraftOutput", "Paragraph"]
