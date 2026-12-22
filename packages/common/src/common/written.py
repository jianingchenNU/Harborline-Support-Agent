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


def normalise(text: str) -> str:
    """The one normalisation of every reader (see the module docstring)."""
    text = _ODD_BLANK_BETWEEN_DIGITS.sub(SPLIT, html.unescape(text).translate(_LETTER_SYMBOLS))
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
    r"|(?P<num>\d+(?:(?:[.,']| (?=\d{3}(?!\d)))\d+)*(?:[.,](?:--|-|\u2013))?)"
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


# --- number words (en, de, fr, es, it, nl, pt) ------------------------------------------------
NUMBER_WORD_PARTS: tuple[str, ...] = (
    # en
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
    "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
    "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred",
    "hundreds", "thousand", "thousands", "million", "millions", "billion", "dozen", "and",
    # de
    "ein", "eins", "eine", "einen", "zwei", "drei", "vier", "fünf", "fuenf", "sechs", "sech",
    "sieben", "sieb", "acht", "neun", "zehn", "elf", "zwölf", "zwoelf", "zwanzig", "dreißig",
    "dreissig", "zig", "hundert", "tausend", "millionen", "milliarde", "und",
    # fr
    "un", "une", "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf", "dix", "onze",
    "douze", "treize", "quatorze", "quinze", "seize", "vingt", "vingts", "trente", "quarante",
    "cinquante", "soixante", "cent", "cents", "mille", "et",
    # es
    "uno", "una", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez",
    "once", "doce", "trece", "catorce", "quince", "dieci", "veinte", "veinti", "treinta",
    "cuarenta", "cincuenta", "sesenta", "setenta", "ochenta", "noventa", "cien", "ciento",
    "cientos", "quinientos", "setecientos", "novecientos", "mil", "millón", "millones", "y",
    # it
    "due", "tre", "tré", "quattro", "cinque", "sei", "sette", "otto", "nove", "dieci", "undici",
    "dodici", "tredici", "quattordici", "quindici", "sedici", "diciassette", "diciotto",
    "diciannove", "venti", "vent", "trenta", "trent", "quaranta", "quarant", "cinquanta",
    "cinquant", "sessanta", "sessant", "settanta", "settant", "ottanta", "ottant", "novanta",
    "novant", "cento", "mila", "milione", "milioni",
    # nl
    "een", "één", "twee", "drie", "vijf", "zes", "zeven", "negen", "tien", "twaalf", "dertien",
    "veertien", "vijftien", "zestien", "zeventien", "achttien", "negentien", "twintig",
    "dertig", "veertig", "vijftig", "zestig", "zeventig", "tachtig", "negentig", "honderd",
    "duizend", "miljoen", "en",
    # pt
    "um", "uma", "dois", "duas", "três", "quatro", "sete", "oito", "dez", "doze", "treze",
    "quatorze", "dezesseis", "dezessete", "dezoito", "dezenove", "vinte", "quarenta",
    "sessenta", "oitenta", "cem", "duzentos", "trezentos", "quatrocentos", "quinhentos",
    "seiscentos", "oitocentos", "milhão", "milhões", "e",
)  # fmt: skip
_JOINERS = frozenset({"and", "und", "et", "y", "e", "en"})
_PARTS = re.compile(
    "(?:"
    + "|".join(sorted({re.escape(p) for p in NUMBER_WORD_PARTS}, key=len, reverse=True))
    + ")",
    re.IGNORECASE,
)
# a number word that is also an ordinary word: after a bare currency it counts only when it ends
# the clause (lead ruling on G2)
AMBIGUOUS_NUMBER_WORDS = frozenset(
    {"one", "once", "une", "un", "una", "uno", "eine", "ein", "een", "um", "uma", "due", "sei"}
)
_WORD_CACHE: dict[str, bool] = {}


def is_number_word(word: str) -> bool:
    """A word made only of number-word parts, not only of joiners ("zweihundert", "five")."""
    key = word.lower()
    known = _WORD_CACHE.get(key)
    if known is not None:
        return known
    pos, found = 0, False
    while pos < len(key):
        m = _PARTS.match(key, pos)
        if m is None or m.end() == pos:
            _WORD_CACHE[key] = False
            return False
        found = found or m.group(0) not in _JOINERS
        pos = m.end()
    if len(_WORD_CACHE) < 4096:
        _WORD_CACHE[key] = found
    return found


# --- unit words: a number before one of them counts that unit, not money (lead ruling (a)) ------
UNIT_WORDS = frozenset(
    {
        # time
        "day", "days", "week", "weeks", "month", "months", "year", "years", "hour", "hours",
        "minute", "minutes", "business", "working",
        "tag", "tage", "tagen", "woche", "wochen", "monat", "monate", "monaten", "jahr", "jahre",
        "jahren", "stunde", "stunden", "werktag", "werktage", "werktagen", "arbeitstage",
        "jour", "jours", "semaine", "semaines", "mois", "an", "ans", "année", "années", "heure",
        "heures", "fois",
        "día", "días", "dia", "dias", "semana", "semanas", "mes", "meses", "año", "años", "hora",
        "horas", "vez", "veces",
        "giorno", "giorni", "settimana", "settimane", "mese", "mesi", "anno", "anni", "ora",
        "ore", "volta", "volte",
        "dag", "dagen", "werkdag", "werkdagen", "weken", "maand", "maanden", "jaar",
        "jaren", "uur", "uren", "keer",
        "ano", "anos", "vezes",
        # quantity
        "carton", "cartons", "pallet", "pallets", "box", "boxes", "case", "cases", "piece",
        "pieces", "pcs", "pc", "unit", "units", "set", "sets", "container", "containers",
        "kg", "kgs", "g", "t", "lb", "lbs", "m", "cm", "mm", "km",
        "karton", "kartons", "palette", "paletten", "stück", "stk", "einheiten",
        "palettes", "pièces", "unités", "cajas", "palés", "piezas", "unidades",
        "cartoni", "pezzi", "unità", "dozen", "doos", "stuks", "eenheden",
        "caixas", "paletes", "peças",
    }
)  # fmt: skip
PAYMENT_PREPOSITIONS = frozenset({"in", "en", "em"})


__all__ = [
    "AMBIGUOUS_NUMBER_WORDS",
    "BRACKETS",
    "CLAUSE_ENDS",
    "NUMBER_WORD_PARTS",
    "PAYMENT_PREPOSITIONS",
    "SIGN_CURRENCIES",
    "SPLIT",
    "UNIT_WORDS",
    "Seq",
    "Token",
    "is_boundary",
    "is_number_word",
    "normalise",
    "tokens",
]
