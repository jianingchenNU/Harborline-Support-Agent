"""The HUMAN latch's text rule (M6.3, features/09 "Buyer asks for a human"): every reply tells
the buyer to answer with the word HUMAN to reach a person. Pure, no model.

A message is a request for a human when its first non-empty line, with surrounding whitespace
and `.!?:,;"'*` removed, is the word HUMAN in any casing. Anything else on that line, or the
word on a later line, is not a request.
"""

from __future__ import annotations

WORD = "human"
_STRIP = " \t\r\n\f\v.!?:,;\"'*"


def is_human_request(text: str) -> bool:
    for line in text.splitlines():
        if line.strip():
            return line.strip(_STRIP).lower() == WORD
    return False


__all__ = ["is_human_request"]
