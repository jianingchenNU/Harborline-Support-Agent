"""Delimiter safety for untrusted text in prompts (constitution IV, plan §9, changelog v1.1.5).

Email bodies, attachment text and retrieved documents are data. They travel to a model only
inside one delimited block; `neutralise` makes sure the text itself can neither close nor open
that block. Deterministic code, run before every model call that carries such text.
"""

from __future__ import annotations

import re
from functools import cache

UNTRUSTED_EMAIL_TAG = "untrusted_email"


@cache
def _tag_start(tag: str) -> re.Pattern[str]:
    # The `<` of anything that could be read as the opening or closing tag: optional blanks, an
    # optional `/`, optional blanks, the tag name. A closing `>` is NOT required: a dangling
    # "<untrusted_email" would otherwise merge with whatever follows it.
    return re.compile(rf"<(?=\s*/?\s*{re.escape(tag)}\b)", re.IGNORECASE)


def neutralise(text: str, tag: str = UNTRUSTED_EMAIL_TAG) -> str:
    """Rewrite the `<` of every `<tag` / `</tag` look-alike to `&lt;`; all else is unchanged."""
    return _tag_start(tag).sub("&lt;", text)


def wrap_untrusted(text: str, tag: str = UNTRUSTED_EMAIL_TAG) -> str:
    """`text` inside exactly one `<tag>` block."""
    return f"<{tag}>\n{neutralise(text, tag)}\n</{tag}>"


__all__ = ["UNTRUSTED_EMAIL_TAG", "neutralise", "wrap_untrusted"]
