"""Money amounts written in a text: the ONE reader of the drafter's code checks
(`guards.output`), the unverified-sender check and the decision API's check of an approver's text
(M6.1 change F, M6.2b; M6 gate round 1, finding 1). Never float: the written number becomes a
`Decimal`, then `Money` minor units.

An amount is a number beside a currency, before or after it:
- an ISO-4217 code in capitals ("EUR 1,150.00", "1.150,00 EUR"), or one of the common codes in any
  case ("960 eur", "usd 12.50", `CASUAL_CODES`);
- a sign: `€`, `$`, `£`, `US$`, `USD$`;
- a currency word, singular or plural, any case, in en/de/fr/es/it/nl/pt (`CURRENCY_WORDS`):
  "960 euros", "50 Pfund Sterling", "12,50 dólares", "40 Australian dollars".
"150,-" is a whole amount. In the number, when both `,` and `.` occur the last one is the decimal
mark; when one of them occurs once and is followed by at most as many digits as the currency's
minor units (and not three), it is the decimal mark; otherwise it groups thousands. A currency
code we do not know, or a number with more decimals than the currency allows, is no amount.

Fail closed (`unreadable_amounts`): a number beside a currency or percent word that cannot be
read (a number word in one of the seven languages, "five percent", "zweihundert Euro"; a "k"
multiplier, "1k euros", "EUR 1.2k") is reported, never guessed and never read as an amount.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from common.money import Money, minor_units

SIGNS: dict[str, str] = {"€": "EUR", "$": "USD", "£": "GBP", "US$": "USD", "USD$": "USD"}
# codes read in any case beside a number ("960 eur"); other codes only in capitals
CASUAL_CODES = frozenset(
    {"eur", "usd", "gbp", "aud", "chf", "cad", "nzd", "jpy", "cny", "sek", "nok", "dkk", "pln"}
)

# currency word (a lower-case regex fragment) -> ISO code; matched in any case, longest first
CURRENCY_WORDS: dict[str, str] = {
    # AUD before USD: "Australian dollars" is not "dollars"
    r"australian\s+dollars?": "AUD",
    r"australische[n]?\s+dollars?": "AUD",
    r"dollars?\s+australiens?": "AUD",
    r"d[óo]lar(?:es)?\s+australian[oa]s?": "AUD",
    r"dollar[oi]\s+australian[oi]": "AUD",
    r"u\.?s\.?[\s-]?dollars?": "USD",
    r"dollars?\s+am[ée]ricains?": "USD",
    r"d[óo]lar(?:es)?\s+(?:estadounidenses?|americanos?|norte-?americanos?)": "USD",
    r"dollar[oi]\s+american[oi]": "USD",
    r"amerikaanse\s+dollars?": "USD",
    r"dollars?": "USD",
    r"d[óo]lar(?:es)?": "USD",
    r"dollar[oi]": "USD",
    r"pounds?\s+sterling": "GBP",
    r"pfund\s+sterling": "GBP",
    r"livres?\s+sterling": "GBP",
    r"libras?\s+esterlinas?": "GBP",
    r"pond\s+sterling": "GBP",
    r"pounds?": "GBP",
    r"pfund": "GBP",
    r"sterlin[ae]": "GBP",
    r"pond(?:en)?": "GBP",
    r"euro(?:s|'s)?": "EUR",
}
_WORD = "|".join(sorted(CURRENCY_WORDS, key=len, reverse=True))
_WORD_RES = [(re.compile(rf"(?:{w})", re.IGNORECASE), code) for w, code in CURRENCY_WORDS.items()]

_SIGN = r"(?:USD\$|US\$|[€$£])"
_CASUAL = "|".join(sorted(CASUAL_CODES))
_CODE = rf"(?:[A-Z]{{3}}|(?i:{_CASUAL}))"
_CUR_BEFORE = rf"(?:{_SIGN}|{_CODE})"
_CUR_AFTER = rf"(?:{_SIGN}|(?i:{_WORD})|{_CODE})"
# grouped thousands (",", ".", "'", blanks) with an optional decimal part, or plain digits; a
# whole amount may end in ",-" ("150,-")
_NUM = r"(?:\d{1,3}(?:[.,'\u00a0\u202f ]\d{3})+(?:[.,]\d{1,3})?|\d+(?:[.,]\d{1,3})?)(?:,-)?"
_AMOUNT = re.compile(
    rf"(?<![\w.,/-])(?:(?P<c1>{_CUR_BEFORE})\s?(?P<n1>{_NUM})(?![\d.,]\d)"
    rf"|(?P<n2>{_NUM})\s?(?P<c2>{_CUR_AFTER}))(?![A-Za-z0-9])"
)


def _currency(raw: str) -> str | None:
    if raw in SIGNS:
        return SIGNS[raw]
    if re.fullmatch(r"[A-Z]{3}", raw) or raw.lower() in CASUAL_CODES:
        return raw.upper()
    for pattern, code in _WORD_RES:
        if pattern.fullmatch(raw):
            return code
    return None


def _number(raw: str, decimals: int) -> Decimal | None:
    text = re.sub(r"['\u00a0\u202f ]", "", raw.removesuffix(",-"))
    commas, dots = text.count(","), text.count(".")
    if commas and dots:
        mark = "," if text.rfind(",") > text.rfind(".") else "."
    elif commas + dots == 1:
        sep = "," if commas else "."
        tail = text.rsplit(sep, 1)[1]
        mark = sep if 0 < len(tail) <= max(decimals, 2) and len(tail) != 3 else ""
    else:
        mark = ""
    if mark:
        whole, _, frac = text.rpartition(mark)
        text = f"{whole.replace(',', '').replace('.', '')}.{frac}"
    else:
        text = text.replace(",", "").replace(".", "")
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def amounts_in_text(text: str) -> list[Money]:
    """Every money amount of `text`, in order of appearance (an unknown currency is no amount)."""
    found: list[Money] = []
    for match in _AMOUNT.finditer(text):
        currency = _currency(match.group("c1") or match.group("c2") or "")
        if currency is None:
            continue
        try:
            decimals = minor_units(currency)
        except ValueError:
            continue
        value = _number(match.group("n1") or match.group("n2") or "", decimals)
        if value is None:
            continue
        try:
            found.append(Money.from_decimal(value, currency))
        except ValueError:
            continue
    return found


# --- fail closed: numbers that cannot be read beside money or a percentage -----------------------
# The parts number words are made of, en/de/fr/es/it/nl/pt (a compound such as "zweihundert",
# "doscientos" or "vijfentwintig" is a run of them). A token that is only a joining word ("und",
# "en", "et", "y", "e") is no number.
NUMBER_WORD_PARTS: tuple[str, ...] = (
    # en
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
    "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
    "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred",
    "hundreds", "thousand", "thousands", "million", "millions", "billion", "dozen", "and",
    # de
    "ein", "eins", "eine", "zwei", "drei", "vier", "fünf", "fuenf", "sechs", "sech", "sieben",
    "sieb", "acht", "neun", "zehn", "elf", "zwölf", "zwoelf", "zwanzig", "dreißig", "dreissig",
    "zig", "hundert", "tausend", "millionen", "milliarde", "und",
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
_PERCENT_WORDS = (
    "%", "per cent", "percent", "prozent", "pour cent", "por ciento", "per cento", "procent",
    "por cento",
)  # fmt: skip
_PCT = "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in _PERCENT_WORDS)
_MONEY_OR_PCT_AFTER = rf"(?:{_SIGN}|(?i:{_WORD})|{_CODE}|(?i:{_PCT}))"
_LETTERS = r"[^\W\d_]+(?:-[^\W\d_]+)*"  # a word, hyphenated parts allowed
# a currency or percent word after the word, not followed by a number of its own ("balance due
# EUR 1,150.00": the code belongs to the amount after it)
_WORD_BEFORE = re.compile(
    rf"(?<![\w-])(?P<w>{_LETTERS})\s+(?P<c>{_MONEY_OR_PCT_AFTER})(?![A-Za-z0-9])(?!\s?\d)"
)
# a currency (sign, code or word) before the word, not the end of an amount of its own
# ("11,000.00 EUR due": the code belongs to the number before it; "due" is not the Italian two)
_WORD_AFTER = re.compile(
    rf"(?<![\w.,/-])(?<!\d\s)(?P<c>{_SIGN}|(?i:{_WORD})|{_CODE})(?:\s+|(?<=[€$£]))(?P<w>{_LETTERS})(?![\w-])"
)
_KILO = r"\d+(?:[.,]\d+)?\s?[kK]"
_KILO_AMOUNT = re.compile(
    rf"(?<![\w.,/-])(?:{_CUR_BEFORE}\s?{_KILO}(?![A-Za-z0-9])"
    rf"|{_KILO}\s?{_MONEY_OR_PCT_AFTER}(?![A-Za-z0-9]))"
)


def _is_number_word(token: str) -> bool:
    parts = [p for p in re.split(r"-", token) if p]
    if not parts:
        return False
    found: list[str] = []
    for part in parts:
        pieces = _PARTS.findall(part)
        if "".join(pieces).lower() != part.lower():
            return False
        found += [p.lower() for p in pieces]
    return any(p not in _JOINERS for p in found)


def _money_or_percent(raw: str) -> bool:
    if re.fullmatch(rf"(?i:{_PCT})", raw):
        return True
    currency = _currency(raw)
    if currency is None:
        return False
    try:
        minor_units(currency)
    except ValueError:
        return False
    return True


def unreadable_amounts(text: str) -> list[str]:
    """The fragments of `text` where a number that cannot be read stands beside a currency or
    percent word: a number word ("five percent", "zweihundert Euro") or a "k" multiplier ("1k
    euros", "EUR 1.2k"). Each is a finding of its own (`unreadable_amount`), never an amount."""
    found: list[tuple[int, str]] = []
    for match in _KILO_AMOUNT.finditer(text):
        found.append((match.start(), match.group(0)))
    for pattern in (_WORD_BEFORE, _WORD_AFTER):
        for match in pattern.finditer(text):
            if _is_number_word(match.group("w")) and _money_or_percent(match.group("c")):
                found.append((match.start(), match.group(0)))
    return [fragment for _, fragment in sorted(found)]


__all__ = ["CASUAL_CODES", "CURRENCY_WORDS", "SIGNS", "amounts_in_text", "unreadable_amounts"]
