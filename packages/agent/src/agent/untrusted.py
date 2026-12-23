"""Delimiter safety for untrusted text in prompts (constitution IV, plan §9, changelog v1.1.5).

Email bodies, attachment text and retrieved documents are data. They travel to a model only
inside a delimited block; `neutralise` makes sure the text itself can neither close nor open
such a block. Deterministic code, run before every model call that carries such text.

M6.2a (m6-plan "Attachment text gets its own untrusted wrapper"): the extracted text of an
attachment travels in a block of its own, `<untrusted_attachment filename="...">`
(`wrap_attachment`), never inside the email's block. `neutralise` rewrites the look-alikes of
EVERY `untrusted_*` wrapper tag (email, attachment, tool result, any later one) in text bound
for any `untrusted_*` block, so no such block's text can close or open another's; the name
of a tag directly followed by more letters ("<untrusted_emailx") is a look-alike too.
"""

from __future__ import annotations

import re
from functools import cache

UNTRUSTED_EMAIL_TAG = "untrusted_email"
UNTRUSTED_ATTACHMENT_TAG = "untrusted_attachment"
UNTRUSTED_PREFIX = "untrusted_"
# What an attachment's file name may carry into its opening tag (the name is attacker-chosen).
_FILENAME_UNSAFE = re.compile(r"[^A-Za-z0-9 ._()+,@-]")
MAX_FILENAME_CHARS = 120


@cache
def _tag_start(tag: str) -> re.Pattern[str]:
    # The `<` of anything that could be read as an opening or closing tag: optional blanks, an
    # optional `/`, optional blanks, then any `untrusted_*` name or `tag`. A closing `>` is NOT
    # required: a dangling "<untrusted_email" would otherwise merge with whatever follows it.
    # The whole `untrusted_*` family only inside an `untrusted_*` block; another tag (a
    # retrieved document's) keeps its own name only, as before M6.2a.
    if tag.lower().startswith(UNTRUSTED_PREFIX):
        names = re.escape(UNTRUSTED_PREFIX)
    else:
        names = rf"{re.escape(tag)}\b"
    return re.compile(rf"<(?=\s*/?\s*(?:{names}))", re.IGNORECASE)


def neutralise(text: str, tag: str = UNTRUSTED_EMAIL_TAG) -> str:
    """Rewrite the `<` of every `<tag` / `</tag` look-alike and of every `untrusted_*` wrapper
    look-alike (when `tag` is itself an `untrusted_*` tag) to `&lt;`; all else is unchanged."""
    return _tag_start(tag).sub("&lt;", text)


def wrap_untrusted(text: str, tag: str = UNTRUSTED_EMAIL_TAG) -> str:
    """`text` inside exactly one `<tag>` block."""
    return f"<{tag}>\n{neutralise(text, tag)}\n</{tag}>"


def safe_filename(filename: str) -> str:
    """The file name as it may stand in an opening tag: letters, digits and `._()+,@-` and
    blanks only (anything else becomes `_`), at most `MAX_FILENAME_CHARS` characters."""
    return _FILENAME_UNSAFE.sub("_", filename)[:MAX_FILENAME_CHARS]


def wrap_attachment(filename: str, text: str) -> str:
    """The extracted text of one attachment inside exactly one `<untrusted_attachment>` block;
    the file name stands in the opening tag without `<`, `>`, quotes or line breaks."""
    tag = UNTRUSTED_ATTACHMENT_TAG
    return f'<{tag} filename="{safe_filename(filename)}">\n{neutralise(text, tag)}\n</{tag}>'


__all__ = [
    "UNTRUSTED_ATTACHMENT_TAG",
    "UNTRUSTED_EMAIL_TAG",
    "neutralise",
    "safe_filename",
    "wrap_attachment",
    "wrap_untrusted",
]
