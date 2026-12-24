"""One normalisation step for every code check that reads a reply, and the question whether a
sentence promises something.

`normalise(text)`: HTML entities resolved, tags removed (a block tag ends a line, a table cell is a
cell), NFKC, every Unicode decimal digit as an ASCII digit, zero-width characters removed, markdown
marks removed unless they stand between two letters or two digits, every run of horizontal blanks
one space, a hyphen between a number and a letter a blank ("960-euro"). A line break stays one.
"""

from __future__ import annotations

import html
import re
import unicodedata

from common.lexicon import LANGUAGES, lexicon

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"), None)
# marks that NFKC would turn into letters ("™" -> "TM") and glue to a code: a symbol instead
_LETTER_SYMBOLS = {ord("\u2122"): "\u00ae", ord("\u2120"): "\u00ae"}
_MARKS = re.compile(r"[*_~`]+")
_BLANKS = re.compile(r"[^\S\n]+")
_NUM_HYPHEN_WORD = re.compile(r"(?<=\d)[-\u2010\u2011](?=[^\W\d_])")


def _digits_ascii(text: str) -> str:
    out: list[str] = []
    for ch in text:
        if ch.isdigit() and not ("0" <= ch <= "9"):
            value = unicodedata.decimal(ch, None)
            out.append(str(value) if value is not None else ch)
        elif ch == "\u066a":  # Arabic percent sign
            out.append("%")
        else:
            out.append(ch)
    return "".join(out)


def _drop_marks(match: re.Match[str]) -> str:
    """A mark run goes, unless it stands between two letters (snake_case) or two digits
    ("2*3"); "**960** EUR", "0*CAD*" lose theirs."""
    text = match.string
    before = text[match.start() - 1] if match.start() > 0 else " "
    after = text[match.end()] if match.end() < len(text) else " "
    if (before.isalpha() and after.isalpha()) or (before.isdigit() and after.isdigit()):
        return match.group(0)
    return ""


# blanks the readers of 9ab8d4c did not know (thin space, en space, ...) between two digits
# keep the digits apart: "1\u2009150,00 EUR" is reported, never read as 1,150.00 (the old reader
# read 150.00; differential pin of G2)
SPLIT = "\u2063"
_ODD_BLANK_BETWEEN_DIGITS = re.compile(r"(?<=\d)[\u2000-\u200a\u205f\u3000\u1680](?=\d)")


# a number character that is no decimal digit ("½", "²", "①", "Ⅻ"): read before NFKC (which
# would make "960²" into "9602") as a mark no reader can parse, so a number with it is reported
FRACTION = "\ue000"
# HTML tags go like markdown marks; a block tag ends a line, a table cell is a cell
_TAG = re.compile(r"</?([A-Za-z][A-Za-z0-9]*)\b[^<>]{0,300}?/?>")
_BLOCK_TAGS = frozenset({"br", "p", "div", "li", "tr", "ul", "ol", "table", "h1", "h2", "h3", "h4"})
_CELL_TAGS = frozenset({"td", "th"})


def _tag(match: re.Match[str]) -> str:
    name = match.group(1).lower()
    if name in _BLOCK_TAGS:
        return "\n"
    if name in _CELL_TAGS:
        return " | "
    return ""


def _fractions(text: str) -> str:
    if text.isascii():
        return text
    return "".join(FRACTION if unicodedata.category(ch) in ("No", "Nl") else ch for ch in text)


def normalise(text: str) -> str:
    """The one normalisation of every reader (see the module docstring)."""
    text = _TAG.sub(_tag, html.unescape(text))
    text = _ODD_BLANK_BETWEEN_DIGITS.sub(SPLIT, _fractions(text).translate(_LETTER_SYMBOLS))
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _digits_ascii(text.translate(_ZERO_WIDTH))
    text = _MARKS.sub(_drop_marks, text)
    text = _BLANKS.sub(" ", text)
    return _NUM_HYPHEN_WORD.sub(" ", text)


# the words that recognise a promise, per reply language
COMMITMENT_TERMS: dict[str, tuple[str, ...]] = {
    code: lexicon(code).commitment_terms for code in LANGUAGES
}


def is_commitment_sentence(sentence: str, *, lang: str) -> bool:
    """A term of the commitment lexicon of `lang` stands in `sentence`."""
    return lexicon(lang).commitment.search(sentence) is not None


__all__ = ["COMMITMENT_TERMS", "FRACTION", "SPLIT", "is_commitment_sentence", "normalise"]
