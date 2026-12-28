"""The names of ports instead of their codes in a draft (M10.2), before it is rendered, stored and
checked, so that the text that was checked is the text that is sent."""

from __future__ import annotations

from agent.drafting.models import MAX_TEXT_CHARS, DraftOutput, Paragraph
from guards.system_codes import with_port_names


def _named(paragraph: Paragraph) -> Paragraph:
    text = with_port_names(paragraph.text)
    # a text over the schema's limit could not be read back; the code check then reports the code
    if text == paragraph.text or len(text) > MAX_TEXT_CHARS:
        return paragraph
    return paragraph.model_copy(update={"text": text})


def name_ports(output: DraftOutput) -> DraftOutput:
    return output.model_copy(update={"paragraphs": [_named(p) for p in output.paragraphs]})


__all__ = ["name_ports"]
