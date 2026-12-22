"""One normalisation step and one tokeniser for every reader of written amounts, percentages and
dates (M6 gate round 2, finding 2): `common.money_text`, `guards.output` and, through them, the
drafter's code checks, the unverified-sender check, the evidence side and the decision API.

`normalise(text)` is the only normalisation: HTML entities resolved ("&nbsp;"), "™" made a
symbol, NFKC (full-width and other compatibility forms), every Unicode decimal digit as an ASCII
digit, the Arabic percent sign as `%`, zero-width characters removed, markdown emphasis and code
marks (`* _ ~` and backticks) removed unless they stand between two letters (snake_case) or two
digits ("2*3"), every run of horizontal blanks one space, `\r\n` one line break, a hyphen between
a number and a letter a blank ("960-euro", "5-percent"), and a blank the old reader did not know
(thin space, ...) between two digits a separator `SPLIT`, so the digits stay apart. A line break
stays a line break: it ends a clause.

`tokens(text)` cuts the normalised text once, left to right, in linear time: numbers (a digit
group with `.`, `,`, `'` separators, or a blank before exactly three digits, and an optional
whole-amount suffix ",-"), words, currency signs, `%`, blanks, line breaks and single
punctuation marks. The readers apply their rules to these tokens and their nearest neighbours.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from typing import Literal, cast

from common.lexicon import LANGUAGES, lexicon

Kind = Literal["num", "word", "sign", "pct", "sp", "nl", "p"]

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


@dataclass(frozen=True, slots=True)
class Token:
    kind: Kind
    text: str
    start: int
    end: int


SIGN_CURRENCIES: dict[str, str] = {
    "€": "EUR",
    "$": "USD",
    "£": "GBP",
    "US$": "USD",
    "USD$": "USD",
    "A$": "AUD",
    "AU$": "AUD",
    "C$": "CAD",
    "CA$": "CAD",
    "NZ$": "NZD",
    "HK$": "HKD",
    "¥": "",  # yen or yuan: a currency, but which one cannot be read
}
_SIGN = "|".join(re.escape(s) for s in sorted(SIGN_CURRENCIES, key=len, reverse=True))
_TOKEN = re.compile(
    r"(?P<nl>\n)"
    r"|(?P<sp> )"
    rf"|(?P<sign>{_SIGN})"
    r"|(?P<num>[\d\ue000]+(?:(?:[.,']| (?=\d{3}(?!\d)))[\d\ue000]+)*(?:[.,](?:--|-|\u2013))?)"
    r"|(?P<word>[^\W\d_]+)"
    r"|(?P<pct>%)"
    r"|(?P<p>.)",
    re.DOTALL,
)


def tokens(normalised: str) -> list[Token]:
    """The tokens of an already normalised text (`normalise`), in order."""
    out: list[Token] = []
    for m in _TOKEN.finditer(normalised):
        kind = cast(Kind, m.lastgroup)
        out.append(Token(kind, m.group(0), m.start(), m.end()))
    return out


CLAUSE_ENDS = frozenset(".;!?:,")
BRACKETS = frozenset("()[]{}\"'\u201c\u201d\u201e\u00ab\u00bb\u2018\u2019")


def is_boundary(tok: Token | None) -> bool:
    """End of text, a line break or a clause-ending mark."""
    return tok is None or tok.kind == "nl" or (tok.kind == "p" and tok.text in CLAUSE_ENDS)


class Seq:
    """Neighbour lookups over a token list (blanks and brackets skipped, never a line break)."""

    def __init__(self, toks: list[Token]) -> None:
        self.toks = toks

    def at(self, i: int) -> Token | None:
        return self.toks[i] if 0 <= i < len(self.toks) else None

    def next(self, i: int, *, brackets: bool = True, nl: int = 0) -> int | None:
        """Index of the next meaningful token after `i`: blanks skipped, brackets too when
        `brackets`, at most `nl` line breaks crossed; None at the end."""
        j, crossed = i + 1, 0
        while j < len(self.toks):
            t = self.toks[j]
            if t.kind == "sp" or (brackets and t.kind == "p" and t.text in BRACKETS):
                j += 1
                continue
            if t.kind == "nl" and crossed < nl:
                crossed += 1
                j += 1
                continue
            return j
        return None

    def prev(self, i: int, *, brackets: bool = True, nl: int = 0) -> int | None:
        j, crossed = i - 1, 0
        while j >= 0:
            t = self.toks[j]
            if t.kind == "sp" or (brackets and t.kind == "p" and t.text in BRACKETS):
                j -= 1
                continue
            if t.kind == "nl" and crossed < nl:
                crossed += 1
                j -= 1
                continue
            return j
        return None


__all__ = [
    "BRACKETS",
    "CLAUSE_ENDS",
    "COMMITMENT_TERMS",
    "SIGN_CURRENCIES",
    "SPLIT",
    "Seq",
    "Token",
    "is_boundary",
    "is_commitment_sentence",
    "normalise",
    "tokens",
]


# --- commitment wording -------------------------------------------------------------------------
# the lexicon of each reply language (`common.lexicon`); a sentence is judged with ONE language
COMMITMENT_TERMS: dict[str, tuple[str, ...]] = {
    code: lexicon(code).commitment_terms for code in LANGUAGES
}


def is_commitment_sentence(sentence: str, *, lang: str) -> bool:
    """A term of the commitment lexicon of `lang` stands in `sentence`."""
    return lexicon(lang).commitment.search(sentence) is not None
