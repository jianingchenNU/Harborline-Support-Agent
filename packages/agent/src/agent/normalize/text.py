"""HTML → text and quote/signature stripping (FR-INT-05). Pure functions.

`strip_quotes_and_signature` gives the newest message only: it cuts at the first reply header
("On … wrote:" and its forms in de, fr, es, it, nl, pt, da, sv), "Original Message" separator,
Outlook header block or signature delimiter (`-- `), and drops every `>` quoted line. Closing
formulas ("Kind regards …") are kept: without a delimiter they cannot be told from content.
The full body stays on the message row for the case file.
"""

from __future__ import annotations

import re

from inscriptis import get_text  # pyright: ignore[reportMissingTypeStubs]

_TAG = re.compile(r"<[^>]*>")
_SCRIPT_STYLE = re.compile(r"<(script|style)\b.*?(</\1\s*>|\Z)", re.IGNORECASE | re.DOTALL)
_LIST_ITEM = re.compile(r"<(/?)li\b", re.IGNORECASE)


def html_to_text(html: str) -> str:
    """Visible text of `html`; block elements and `<br>` become line breaks."""
    if not html.strip():
        return ""
    try:
        # List items as plain blocks: one line each, without inscriptis' "* " / "1. " bullets.
        return get_text(_LIST_ITEM.sub(r"<\1div", html))
    except Exception:  # lxml refuses some inputs; fall back to dropping the markup
        return _TAG.sub(" ", _SCRIPT_STYLE.sub(" ", html))


# "On Tue, 15 Dec 2026 at 10:00, Anna <a@x.example> wrote:" and equivalents, on one line.
_REPLY_HEADER = re.compile(
    r"""^\s*(?:
        On\s.+\swrote\s*:                                  # en
      | Am\s.+\sschrieb\b.*:                               # de
      | Le\s.+\sa\s+écrit\s*:                              # fr
      | El\s.+\sescribió\s*:                               # es
      | Il\s.+\sha\s+scritto\s*:                           # it
      | Op\s.+\s(?:schreef|heeft\s.+\sgeschreven)\b.*:     # nl
      | (?:Em|No\sdia|A)\s.+\sescreveu\s*:                 # pt
      | (?:Den|På)\s.+\sskrev\b.*:                         # da, sv
    )\s*$""",
    re.IGNORECASE | re.VERBOSE,
)
# The same header wrapped by the mail client: "On …, Anna Berg" / "<a@x.example> wrote:".
_WRAPPED_FIRST = re.compile(r"^\s*(?:On|Am|Le|El|Il|Op|Em|Den|På)\s.*[^.!?\s]\s*$", re.IGNORECASE)
_WRAPPED_SECOND = re.compile(
    r".*(?:\swrote|\sschrieb|\sa\s+écrit|\sescribió|\sha\s+scritto|\sschreef|\sescreveu|\sskrev)"
    r"\s*:\s*$",
    re.IGNORECASE,
)
_SEPARATOR = re.compile(
    r"""^\s*-{2,}\s*(?:
        Original\s+Message | Ursprüngliche\s+Nachricht | Message\s+d['\u2019]origine
      | Mensaje\s+original | Messaggio\s+originale | Oorspronkelijk\s+bericht
      | Mensagem\s+original | Oprindelig\s+meddelelse | Ursprungligt\s+meddelande
    )\s*-{2,}\s*$""",
    re.IGNORECASE | re.VERBOSE,
)
# Outlook header block: a "From:" line directly followed by a "Sent:"/"Date:" line.
_FROM_LINE = re.compile(r"^\s*(?:From|Von|De|Da|Van|Fra|Från)\s*:\s*\S", re.IGNORECASE)
_SENT_LINE = re.compile(
    r"^\s*(?:Sent|Date|Gesendet|Datum|Envoyé|Enviado|Enviada|Fecha|Inviato|Data|Verzonden|Sendt"
    r"|Dato|Skickat)\s*:\s*\S",
    re.IGNORECASE,
)


def _is_quoted(line: str) -> bool:
    return line.lstrip().startswith(">")


def _is_cut(lines: list[str], i: int) -> bool:
    line = lines[i]
    if line.rstrip() == "--":  # "-- " (RFC 3676), also when the client dropped the blank
        return True
    if _SEPARATOR.match(line) or _REPLY_HEADER.match(line):
        return True
    following = lines[i + 1] if i + 1 < len(lines) else None
    if following is None:
        return False
    if _FROM_LINE.match(line) and _SENT_LINE.match(following):
        return True
    return bool(
        _WRAPPED_FIRST.match(line)
        and following.strip()
        and not _is_quoted(following)
        and _WRAPPED_SECOND.match(following)
    )


def strip_quotes_and_signature(text: str) -> str:
    """The newest message of `text`: no quoted history, no signature block, trimmed."""
    lines = text.replace("\r\n", "\n").split("\n")
    kept: list[str] = []
    for i, line in enumerate(lines):
        if _is_quoted(line):
            continue
        if _is_cut(lines, i):
            break
        kept.append(line)
    return "\n".join(kept).strip()


__all__ = ["html_to_text", "strip_quotes_and_signature"]
