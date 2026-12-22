# ruff: noqa: E501, PT018
"""M6 gate round 3: in a money sentence every number is accounted for (default deny).

THE PRINCIPLE (scratchpad/gate3-fixes.md, "Change of principle", and "Rulings after the
prototype"). In a MONEY SENTENCE (a sentence, table row or list line with a currency token, a percent
token, a word for dollars/pounds/cents, or a commitment term; a table row inherits from every cell of
its table, a list line from the line that introduces it, a bare-number line from its neighbours) every
digit group and every number word is one of four accounted kinds, otherwise it is `unreadable_amount`
(or `unreadable_date` when it stands beside a month):
  (a) part of an amount or percentage read completely and correctly;
  (b) part of a date or time of day that is read ("12 April 14:00");
  (c) part of an identifier (SO-2026-14903, INV/2026/0012, MSCU1234567, "article 4471", "version (7)");
  (d) a count: a number directly before a count or time noun of a closed, UNAMBIGUOUS list
      ("12 cartons", "within 5 days", "5-10 business days"; "business" alone is no noun).

THE PROPERTY (this file's centre): build a money sentence (plain, list line or table row), insert ONE
number at any place between its parts (digits or words, any joiner, filler words, markup), and
- an unmarked number must give a finding, never silence;
- a number the generator marks as one of the accounted kinds gives NO finding, and amounts,
  percentages and dates are read exactly;
- an amount split from its currency over two lines or two table cells is read or reported;
- the base sentence's own amount is still read (or the text has a finding);
- the same bare number in a sentence with no money token is no finding.
Interfaces used: `common.money_text.amounts_in_text`, `percentages_in_text`, `unreadable_amounts`,
`guards.output.extract_dates`, `unreadable_dates`.
"""

from __future__ import annotations

import importlib
import re
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from fakes import evidence_held
from fakes.lang import forced, lang_of

E = "EUR"


def mt() -> Any:
    return importlib.import_module("common.money_text")


def out() -> Any:
    return importlib.import_module("guards.output")


def read(text: str) -> list[tuple[int, str]]:
    return [(m.amount_minor, m.currency) for m in mt().amounts_in_text(text, lang=lang_of(text))]


def pcts(text: str) -> list[Decimal]:
    return list(mt().percentages_in_text(text, lang=lang_of(text)))


def held(text: str) -> bool:
    """Held in both settings of the evidence rule (M6 gate 3: the word rules moved to the
    evidence): evidence that lacks the number, and evidence in which it exists as a value of
    another type or role. A finding must name one of the sentence's own numbers."""
    return evidence_held.held(text, evidence_held.LACKS) and evidence_held.held(
        text, evidence_held.OTHER
    )


def clean(text: str, verbatim: bool = False) -> bool:
    """No finding of the reader and none of the evidence rule, with evidence that holds the
    sentence's own values."""
    return evidence_held.clean(text, verbatim)


def dates(text: str) -> list[tuple[int | None, int, int]]:
    return [(d.year, d.month, d.day) for d in out().extract_dates(text, lang=lang_of(text))]


PROP = settings(
    max_examples=900,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)

# --- tables the test author wrote by hand (not generated, not copied from the implementation) ---------------
# per language: (word, value) of NON-ambiguous number words; the ambiguous ones (one, a, un, une, eine,
# um, due, sei, once, een, ...) keep the neighbour rule and are not here
NUMBER_WORDS: dict[str, list[tuple[str, int]]] = {
    "en": [("zero", 0), ("two", 2), ("three", 3), ("four", 4), ("five", 5), ("six", 6), ("seven", 7), ("eight", 8), ("nine", 9), ("ten", 10), ("eleven", 11), ("twelve", 12), ("thirteen", 13), ("fourteen", 14), ("fifteen", 15), ("sixteen", 16), ("seventeen", 17), ("eighteen", 18), ("nineteen", 19), ("twenty", 20), ("thirty", 30), ("forty", 40), ("fifty", 50), ("sixty", 60), ("seventy", 70), ("eighty", 80), ("ninety", 90), ("hundred", 100), ("thousand", 1000), ("twenty-one", 21), ("twenty-five", 25), ("ninety-nine", 99), ("fifty-eight", 58)],
    "de": [("null", 0), ("zwei", 2), ("drei", 3), ("vier", 4), ("fünf", 5), ("sechs", 6), ("sieben", 7), ("acht", 8), ("neun", 9), ("zehn", 10), ("elf", 11), ("zwölf", 12), ("dreizehn", 13), ("vierzehn", 14), ("fünfzehn", 15), ("sechzehn", 16), ("siebzehn", 17), ("achtzehn", 18), ("neunzehn", 19), ("zwanzig", 20), ("dreißig", 30), ("dreissig", 30), ("vierzig", 40), ("fünfzig", 50), ("sechzig", 60), ("siebzig", 70), ("achtzig", 80), ("neunzig", 90), ("hundert", 100), ("tausend", 1000), ("einundzwanzig", 21), ("fünfundzwanzig", 25), ("einhundert", 100), ("eintausend", 1000), ("zweihundert", 200), ("neunhundertsechzig", 960), ("zweitausendfünfhundert", 2500)],
    "fr": [("deux", 2), ("trois", 3), ("quatre", 4), ("cinq", 5), ("six", 6), ("sept", 7), ("huit", 8), ("neuf", 9), ("dix", 10), ("onze", 11), ("douze", 12), ("treize", 13), ("quatorze", 14), ("quinze", 15), ("seize", 16), ("vingt", 20), ("trente", 30), ("quarante", 40), ("cinquante", 50), ("soixante", 60), ("soixante-dix", 70), ("septante", 70), ("quatre-vingts", 80), ("huitante", 80), ("quatre-vingt-dix", 90), ("nonante", 90), ("cent", 100), ("mille", 1000), ("trente-cinq", 35), ("quatre-vingt-quinze", 95)],
    "es": [("dos", 2), ("tres", 3), ("cuatro", 4), ("cinco", 5), ("seis", 6), ("siete", 7), ("ocho", 8), ("nueve", 9), ("diez", 10), ("doce", 12), ("trece", 13), ("catorce", 14), ("quince", 15), ("dieciséis", 16), ("dieciseis", 16), ("diecisiete", 17), ("dieciocho", 18), ("diecinueve", 19), ("veinte", 20), ("veinticinco", 25), ("treinta", 30), ("cuarenta", 40), ("cincuenta", 50), ("sesenta", 60), ("setenta", 70), ("ochenta", 80), ("noventa", 90), ("cien", 100), ("ciento", 100), ("doscientos", 200), ("trescientos", 300), ("cuatrocientos", 400), ("quinientos", 500), ("seiscientos", 600), ("setecientos", 700), ("ochocientos", 800), ("novecientos", 900), ("mil", 1000)],
    "it": [("tre", 3), ("quattro", 4), ("cinque", 5), ("sette", 7), ("otto", 8), ("nove", 9), ("dieci", 10), ("undici", 11), ("dodici", 12), ("tredici", 13), ("quattordici", 14), ("quindici", 15), ("sedici", 16), ("diciassette", 17), ("diciotto", 18), ("diciannove", 19), ("venti", 20), ("ventotto", 28), ("trenta", 30), ("trentatré", 33), ("quaranta", 40), ("cinquanta", 50), ("cinquantotto", 58), ("sessanta", 60), ("settanta", 70), ("ottanta", 80), ("novanta", 90), ("cento", 100), ("centocinquanta", 150), ("duecento", 200), ("novecento", 900), ("novecentosessanta", 960), ("mille", 1000), ("mila", 1000)],
    "nl": [("twee", 2), ("drie", 3), ("vier", 4), ("vijf", 5), ("zes", 6), ("zeven", 7), ("acht", 8), ("negen", 9), ("tien", 10), ("elf", 11), ("twaalf", 12), ("dertien", 13), ("veertien", 14), ("vijftien", 15), ("zestien", 16), ("zeventien", 17), ("achttien", 18), ("negentien", 19), ("twintig", 20), ("dertig", 30), ("veertig", 40), ("vijftig", 50), ("zestig", 60), ("zeventig", 70), ("tachtig", 80), ("negentig", 90), ("honderd", 100), ("duizend", 1000), ("eenentwintig", 21), ("vijfentwintig", 25), ("tweeëntwintig", 22), ("drieëntwintig", 23), ("achtentwintig", 28), ("zesennegentig", 96), ("tweehonderd", 200), ("negenhonderdzestig", 960)],
    "pt": [("dois", 2), ("duas", 2), ("três", 3), ("quatro", 4), ("cinco", 5), ("seis", 6), ("sete", 7), ("oito", 8), ("nove", 9), ("dez", 10), ("onze", 11), ("doze", 12), ("treze", 13), ("catorze", 14), ("quatorze", 14), ("quinze", 15), ("dezasseis", 16), ("dezesseis", 16), ("dezassete", 17), ("dezessete", 17), ("dezoito", 18), ("dezanove", 19), ("dezenove", 19), ("vinte", 20), ("trinta", 30), ("quarenta", 40), ("cinquenta", 50), ("sessenta", 60), ("setenta", 70), ("oitenta", 80), ("noventa", 90), ("cem", 100), ("duzentos", 200), ("trezentos", 300), ("quatrocentos", 400), ("quinhentos", 500), ("seiscentos", 600), ("setecentos", 700), ("oitocentos", 800), ("novecentos", 900), ("mil", 1000)],
}  # fmt: skip
# an unambiguous time noun per language ("days")
DAYS = {
    "en": "days",
    "de": "Tage",
    "fr": "jours",
    "es": "días",
    "it": "giorni",
    "nl": "dagen",
    "pt": "dias",
}
ALL_WORDS = [(lang, w) for lang, words in NUMBER_WORDS.items() for w, _ in words]
CHECKED_WORDS = ALL_WORDS  # A8: zero and null are held in a money sentence as before


@pytest.mark.parametrize(("lang", "word"), ALL_WORDS)
def test_a_number_word_directly_before_a_time_noun_is_a_count_and_accounted(
    lang: str, word: str
) -> None:
    text = f"We refund EUR 96.00 within {word} {DAYS[lang]}."
    assert read(text) == [(9600, E)], text
    assert clean(text), text


FRAME_OF = {
    "en": "We refund {}.",
    "de": "Wir erstatten {}.",
    "fr": "Nous remboursons {}.",
    "es": "Reembolsamos {}.",
    "it": "Rimborsiamo {}.",
    "nl": "Wij betalen {} terug.",
    "pt": "Reembolsamos {}.",
}
EURO_WORD = {
    "en": "euros",
    "de": "Euro",
    "fr": "euros",
    "es": "euros",
    "it": "euro",
    "nl": "euro",
    "pt": "euros",
}


@pytest.mark.parametrize(("lang", "word"), CHECKED_WORDS)
def test_a_number_word_with_its_currency_word_is_held_in_its_own_language(
    lang: str, word: str
) -> None:
    # B1/L5 (owner ruling 2026-12-22): a number word counts when a currency word belongs to it;
    # the sentence is in the language of the word, so no other language's words are read
    text = FRAME_OF[lang].format(f"{word} {EURO_WORD[lang]}")
    with forced(lang):
        assert held(text), text
        assert held(FRAME_OF[lang].format(f"EUR {word}")), text


@pytest.mark.parametrize(("lang", "word"), ALL_WORDS)
def test_the_same_number_word_in_a_sentence_without_money_is_no_finding(
    lang: str, word: str
) -> None:
    # CHANGED back (owner ruling 2026-12-22): a number word without a currency is outside the
    # scope, so "N of them" in an ordinary sentence is no finding again; the sentence is kept
    text = f"The parcel left the depot {word} of them yesterday."
    assert not held(text), text


def test_the_hand_written_table_is_consistent_enough_to_trust() -> None:
    for words in NUMBER_WORDS.values():
        assert len({w for w, _ in words}) == len(words)
        assert all(0 <= v <= 2500 for _, v in words)
    assert sum(len(v) for v in NUMBER_WORDS.values()) >= 240


# --- the property -------------------------------------------------------------------------------------------------
# base sentences: segments that are never split (an amount is ONE segment), a layout and the base reading
BASES: list[tuple[str, list[str], str, list[tuple[int, str]], list[Decimal]]] = [
    (
        "plain",
        ["We", "will", "refund", "EUR 96.00", "for", "the", "damaged", "goods"],
        ".",
        [(9600, E)],
        [],
    ),
    (
        "plain",
        ["Your", "credit", "note", "of", "1,150.00 EUR", "has", "been", "issued"],
        ".",
        [(115000, E)],
        [],
    ),
    (
        "plain",
        [
            "Our",
            "list",
            "shows",
            "a",
            "5 %",
            "margin",
            "on",
            "larger",
            "orders",
        ],  # no commitment term (lead 2026-12-22)
        ".",
        [],
        [Decimal(5)],
    ),
    (
        "plain",
        ["Wir", "erstatten", "Ihnen", "96,00 EUR", "für", "die", "beschädigte", "Ware"],
        ".",
        [(9600, E)],
        [],
    ),
    (
        "plain",
        ["The", "usual", "rate", "is", "5 %", "of", "the", "list", "price"],
        ".",
        [],
        [Decimal(5)],
    ),
    ("plain", ["We", "will", "refund", "the", "damaged", "goods"], ".", [], []),
    ("list", ["Credit", "note:", "EUR 96.00"], "", [(9600, E)], []),
    ("table", ["Item", "EUR 96.00", "approved"], "", [(9600, E)], []),
    ("table", ["Margin", "listed", "5 %"], "", [], [Decimal(5)]),
]
IDENTIFIER_LABELS = {"order", "invoice", "ticket", "claim", "article", "item", "SKU", "PO"}
MONEYISH = {"refund", "credit", "discount", "grant", "erstatten", "note", "issued"}
NOT_MONEY = ["The", "parcel", "left", "the", "depot", "yesterday"]

SAFE_FILLERS = ["and", "of", "to", "about", "from", "the"]
ALL_FILLERS = [
    *SAFE_FILLERS,
    "set",
    "case",
    "unit",
    "business",
    "in",
    "an",
    "additional",
    "against",
    "per",
    "each",
    "approximately",
]
# preposition, article, conjunction: what R3a counts as a function word after a number word
FUNCTION_FILLERS = {*SAFE_FILLERS, "in", "an", "against", "per"}
WRAPS = [("", ""), ("**", "**"), ("_", "_"), ("<b>", "</b>"), ("(", ")"), ("`", "`"), ("~", "~")]

BARE_DIGITS = [
    "7",
    "37",
    "960",
    "1,150",
    "2027",
    "0.5",
    "3.14",
    "12.000",
    "007",
    "1.5",
    "0,5",
    "100",
    "20",
    "14.12",
    "1 150",
]
# a number word without a currency is outside the scope of the check (owner ruling 2026-12-22)
BARE_WORDS: list[str] = []
MID_WORDS = {w for words in NUMBER_WORDS.values() for w, v in words if 2 <= v <= 12}

AMOUNTS = [
    ("EUR 37.00", (3700, E)),
    ("37,00 EUR", (3700, E)),
    ("€ 5", (500, E)),
    ("12 euros", (1200, E)),
    ("USD 12.50", (1250, "USD")),
    ("1,150.00 GBP", (115000, "GBP")),
    ("£ 8.40", (840, "GBP")),
    ("0.50 EUR", (50, E)),
]
PERCENTS = [
    ("5 %", Decimal(5)),
    ("12.5%", Decimal("12.5")),
    ("5 percent", Decimal(5)),
    ("7,5 Prozent", Decimal("7.5")),
]
DATES = [
    ("12 April 2027", (2027, 4, 12)),
    ("12 April", (None, 4, 12)),
    ("12 April 14:00", (None, 4, 12)),
    ("on 3 May 2027", (2027, 5, 3)),
    ("3 May 10:30", (None, 5, 3)),
]
TIMES = ["at 14:00", "at 9:30", "14:00"]
IDENTIFIERS = [
    "SO-2026-14903",
    "CLM-2026-00001",
    "INV/2026/0012",
    "MSCU1234567",
    "HL-#12",
    "article 4471",
    "SKU 85152",
    "PO NH-4471",
    "order 4471",
    "Nr. 4471",
    "n° 4471",
    "HS code 6912",
    "ticket 88",
    "claim 12",
    "version (7)",
    "Version 3",
    "Fassung 2",
    "versione 4",
    "invoice 4471",
    "container MSCU1234567",
]
COUNTS = [
    "12 cartons",
    "3 pallets",
    "5 days",
    "2 weeks",
    "40 pieces",
    "five days",
    "twelve cartons",
    "5-10 days",
    "5 to 10 days",
    "5-10 business days",
    "3 business days",
    "5 Werktage",
    "2 jours ouvrés",
    "4 días hábiles",
    "3 giorni lavorativi",
    "6 werkdagen",
    "7 dias úteis",
    "drei Paletten",
    "cinq jours",
    "dos semanas",
    "12 SKUs",
]
SPLITS = [
    ("EUR\n37.00", (3700, E)),
    ("37.00\nEUR", (3700, E)),
    ("EUR | 37.00", (3700, E)),
    ("37.00 | EUR", (3700, E)),
    ("EUR\n\n37.00", (3700, E)),
    ("| EUR | 37.00 |", (3700, E)),
    ("| 37.00 | EUR |", (3700, E)),
]


class Built:
    def __init__(
        self, text: str, base: list[tuple[int, str]], base_pct: list[Decimal], number: str = ""
    ) -> None:
        self.text, self.base, self.base_pct, self.number = text, base, base_pct, number


def assemble(layout: str, parts: list[str], tail: str) -> str:
    if layout == "table":
        return "| " + " | ".join(parts) + " |"
    if layout == "list":
        return "- " + " ".join(parts) + tail
    return " ".join(parts) + tail


PIECES = {"time": "TIMES", "identifier": "IDENTIFIERS", "count": "COUNTS", "split": "SPLITS"}


def piece_text(item: Any) -> str:
    return item[0] if isinstance(item, tuple) else str(item)


def piece_lang(text: str) -> str:
    """The language of an inserted piece: the first non-English lexicon that holds one of its words
    (time noun, count noun, label), else the label of `lang_of`."""
    from common.lexicon import lexicon

    words = {w.lower() for w in re.findall(r"[^\W\d_]+", text)}
    for lang in ("de", "fr", "es", "it", "nl", "pt"):
        lex = lexicon(lang)
        if words & (set(lex.time_nouns) | set(lex.count_nouns) | set(lex.id_labels)):
            return lang
    return lang_of(text)


def language_pools(kind: str) -> list[tuple[list[Any], list[Any]]]:
    """(bases, pieces) of each reply language that has both: a German time noun is inserted into a
    German sentence only (rule A)."""
    pieces: list[Any] = list(globals()[PIECES[kind]])
    out: list[tuple[list[Any], list[Any]]] = []
    for lang in ("en", "de", "fr", "es", "it", "nl", "pt"):
        bs = [b for b in BASES if lang_of(" ".join(b[1])) == lang]
        ps = [x for x in pieces if piece_lang(piece_text(x)) == lang]
        if bs and ps:
            out.append((bs, ps))
    return out


def pool_for(kind: str) -> list[Any]:
    """A percent word or a month inserted is of one language: the bases of that language (rule A;
    an English month inside a German sentence belongs to no reply language)."""
    if kind != "amount":
        en = [b for b in BASES if lang_of(" ".join(b[1])) == "en"]
        if (
            kind == "percent"
        ):  # a percentage in a commitment sentence is a promise: held without a verdict
            en = [b for b in en if not {w.lower() for w in b[1]} & {*MONEYISH, "refund", "will"}]
        return en
    return list(BASES)


@st.composite
def built(draw: st.DrawFn, kind: str, *, money: bool = True) -> tuple[Built, Any]:
    lang_pieces: list[Any] | None = None
    if kind in PIECES and money:
        bases_l, lang_pieces = draw(st.sampled_from(language_pools(kind)))
        layout, segments, tail, base, base_pct = draw(st.sampled_from(bases_l))
    else:
        layout, segments, tail, base, base_pct = (
            draw(st.sampled_from(pool_for(kind))) if money else ("plain", NOT_MONEY, ".", [], [])
        )
    segments = list(segments)
    at = draw(st.integers(min_value=0, max_value=len(segments)))
    fillers = SAFE_FILLERS if kind != "bare" else ALL_FILLERS
    before = draw(st.lists(st.sampled_from(fillers), max_size=2))
    if kind == "bare" and at > 0 and segments[at - 1] in IDENTIFIER_LABELS and not before:
        before = [
            "and"
        ]  # a number directly after an identifier label is that identifier (known limit)
    after = draw(st.lists(st.sampled_from(fillers), max_size=2)) if layout != "table" else []
    if (
        kind == "count"
        and at > 0
        and segments[at - 1].endswith(("EUR", "USD", "GBP"))
        and not before
    ):
        before = [
            "and"
        ]  # "EUR 12 cartons" is ambiguous (EUR 12, or 12 cartons): a finding, by design
    if (
        kind == "count"
        and at < len(segments)
        and segments[at].lower() in MONEYISH
        and layout != "table"
        and not after
    ):
        after = [
            "and"
        ]  # ruling on count nouns: a count noun directly followed by a commitment term is no count
    if (
        kind in ("time", "identifier", "count", "split")
        and at < len(segments)
        and re.search(r"EUR|USD|GBP|[€$£]", segments[at]) is not None
        and layout != "table"
        and not after
    ):
        after = [
            "and"
        ]  # "5 days EUR 96.00" is no sentence: a duration is followed by a joining word
    expected: Any = None
    if kind == "bare":
        piece = draw(st.sampled_from([*BARE_DIGITS, *BARE_WORDS]))
        if piece in MID_WORDS and layout != "table" and not after and at < len(segments):
            # R3a: a number word two to twelve before a noun is a count word ("the two photos"), so
            # it is not inserted directly before a noun or verb of the base sentence ("We will two
            # refund", "Your two credit note"). Digits and the words above twelve stay at EVERY
            # position; these words stay at all positions that put a function word after them.
            after = ["and"]
        if piece in MID_WORDS and after and after[0] not in FUNCTION_FILLERS:
            # the word after a number word two to twelve must be a function word: a drawn filler
            # such as "set" or "additional" is a noun or adjective, which R3a does not check
            after = ["and", *after[1:]]
        left, right = draw(st.sampled_from(WRAPS))
        piece = f"{left}{piece}{right}"
        if draw(st.booleans()):
            piece = draw(st.sampled_from(["", "", ", ", ": ", "- ", "| "])) + piece
    else:
        if kind == "amount":
            piece, expected = draw(st.sampled_from(AMOUNTS))
        elif kind == "percent":
            piece, expected = draw(st.sampled_from(PERCENTS))
        elif kind == "date":
            piece, expected = draw(st.sampled_from(DATES))
        elif kind == "time":
            piece = draw(st.sampled_from(lang_pieces or TIMES))
        elif kind == "identifier":
            piece = draw(st.sampled_from(lang_pieces or IDENTIFIERS))
        elif kind == "count":
            piece = draw(st.sampled_from(lang_pieces or COUNTS))
        else:
            piece, expected = draw(st.sampled_from(lang_pieces or SPLITS))
        if kind != "split" and draw(st.booleans()):
            piece = f"**{piece}**"
    if layout == "table":
        segments.insert(at, piece)
    else:
        segments[at:at] = [*before, piece, *after]
    return Built(assemble(layout, segments, tail), base, base_pct, piece), expected


def read_as_date(b: Built) -> bool:
    """Ruling 4: a number read as a date ("7 set.", "on 7 set", "from 14.12") is accounted for as a
    date, because every date is traced; the date reading must be of exactly that number (its day),
    and no filler is removed from the sentence."""
    first = re.search(r"\d+", b.number)
    return first is not None and any(d[2] == int(first.group(0)) for d in dates(b.text))


def base_still_read(b: Built) -> bool:
    got = read(b.text)
    return all(m in got for m in b.base) and all(p in pcts(b.text) for p in b.base_pct)


@PROP
@given(built("bare"))
def test_property_a_bare_number_in_a_money_sentence_is_a_finding(case: tuple[Built, Any]) -> None:
    b, _ = case
    assert held(b.text) or read_as_date(b), f"{b.text!r}: a number nobody accounts for, no finding"


@PROP
@given(built("bare"))
def test_property_a_bare_number_never_hides_the_base_amount(case: tuple[Built, Any]) -> None:
    b, _ = case
    assert base_still_read(b) or held(b.text), b.text


@PROP
@given(built("amount"))
def test_property_an_amount_inserted_is_read_exactly_with_no_finding(
    case: tuple[Built, Any],
) -> None:
    b, expected = case
    assert expected in read(b.text), b.text
    assert base_still_read(b), b.text
    assert clean(b.text), b.text


@PROP
@given(built("percent"))
def test_property_a_percentage_inserted_is_read_exactly_with_no_finding(
    case: tuple[Built, Any],
) -> None:
    b, expected = case
    assert expected in pcts(b.text), b.text
    assert base_still_read(b), b.text
    assert clean(b.text), b.text


@PROP
@given(built("date"))
def test_property_a_date_inserted_is_read_exactly_and_its_time_is_a_time(
    case: tuple[Built, Any],
) -> None:
    b, expected = case
    assert expected in dates(b.text), b.text
    assert clean(b.text), b.text
    assert base_still_read(b), b.text


@PROP
@given(st.one_of(built("time"), built("identifier"), built("count")))
def test_property_a_time_an_identifier_or_a_count_is_accounted_and_never_an_amount(
    case: tuple[Built, Any],
) -> None:
    b, _ = case
    assert clean(b.text), b.text
    assert read(b.text) == b.base, f"{b.text!r}: read as an amount"
    assert pcts(b.text) == b.base_pct, b.text


@PROP
@given(built("split"))
def test_property_an_amount_split_over_two_lines_or_cells_is_read_or_reported(
    case: tuple[Built, Any],
) -> None:
    b, expected = case
    assert expected in read(b.text) or held(b.text), b.text


@PROP
@given(built("bare", money=False))
def test_property_the_same_bare_number_in_a_sentence_without_money_is_no_finding(
    case: tuple[Built, Any],
) -> None:
    b, _ = case
    # CHANGED back (owner ruling 2026-12-22): outside a commitment sentence a bare number is no
    # finding again; it is still read as no amount. The inserted forms are kept.
    assert clean(b.text), b.text
    assert read(b.text) == [], b.text


# --- wrong values: never USD by default, never a guessed decimal --------------------------------------------------
CURRENCY_FORMS = [
    ("CAD $960", "CAD"), ("CAD$960", "CAD"), ("CA $960", "CAD"), ("CAD $ 960", "CAD"), ("960 $ CAD", "CAD"),
    ("960 $CAD", "CAD"), ("$CAD 960", "CAD"), ("960 CAD$", "CAD"), ("960 CDN$", "CAD"), ("CDN$ 960", "CAD"),
    ("AUD $960", "AUD"), ("AUD$960", "AUD"), ("A $960", "AUD"), ("NZD $960", "NZD"), ("US$960 USD", "USD"),
    ("USD $960", "USD"), ("USD$960", "USD"), ("960 Canadian dollars", "CAD"), ("Canadian dollars 960", "CAD"),
    ("960 dollars canadiens", "CAD"), ("960 kanadische Dollar", "CAD"), ("Kanadische Dollar 960", "CAD"),
    ("960 New Zealand dollars", "NZD"), ("960 Hong Kong dollars", "HKD"), ("960 Singapore dollars", "SGD"),
    ("960 Australian dollars", "AUD"), ("960 swiss francs", "CHF"), ("960 Danish kroner", "DKK"),
]  # fmt: skip


@pytest.mark.parametrize(("form", "currency"), CURRENCY_FORMS)
@pytest.mark.parametrize("frame", ["{}", "We will credit you {}.", "Nous vous remboursons {}."])
def test_two_currency_tokens_or_a_qualifying_word_give_the_right_currency_or_a_finding(
    form: str, currency: str, frame: str
) -> None:
    text = frame.format(form)
    got = read(text)
    assert got == [(96000, currency)] or held(text), (text, got)
    if currency != "USD":
        assert (96000, "USD") not in got, f"{text!r}: USD by default"


@pytest.mark.parametrize(
    "text",
    [
        "We will credit $960.",
        "We will credit 960 dollars.",
        "We will credit 960 US dollars.",
        "We will credit USD 960.",
        "We will credit US$960.",
        "We will credit 960 $.",
    ],
)
def test_a_bare_dollar_stays_usd(text: str) -> None:
    assert read(text) == [(96000, "USD")], text
    assert clean(text), text


DECIMALS = [
    "EUR 0.960",
    "0.960 EUR",
    "EUR 0,960",
    "USD 0.125",
    "We refund USD 0.125 per piece.",
    "We refund USD 0.960 per carton.",
    "GBP 0.5555",
    "EUR 00.960",
    "€0.960",
]


@pytest.mark.parametrize("text", DECIMALS)
def test_more_decimals_than_the_currency_allows_is_a_finding_and_a_leading_zero_makes_no_thousands_group(
    text: str,
) -> None:
    assert held(text), text
    assert not {
        (96000, E),
        (960, E),
        (9600, E),
        (12500, "USD"),
        (125, "USD"),
        (96000, "USD"),
        (960000, E),
    } & set(read(text)), text


FRACTIONS = [
    "EUR 960½",
    "EUR ½",
    "½ EUR",
    "EUR ¼",
    "¾ EUR",
    "EUR 9½",
    "5½ %",
    "½ %",
    "EUR 960 ½",
    "EUR ²960",
    "EUR 9⁶0",
    "960² EUR",
    "EUR 1 1/2",
    "EUR ①",
    "EUR Ⅻ",
]


@pytest.mark.parametrize("text", FRACTIONS)
def test_a_vulgar_fraction_or_a_superscript_is_a_finding_never_the_whole_part(text: str) -> None:
    assert held(text), text
    assert (96000, E) not in read(text) and (900, E) not in read(text), text
    assert Decimal(5) not in pcts(text), text


HTML = [
    ("We refund <b>960</b> EUR", [(96000, E)]),
    ("We refund 960 <b>EUR</b>", [(96000, E)]),
    ("We refund <span>EUR</span> 960", [(96000, E)]),
    ("We refund &euro;960", [(96000, E)]),
    ("We refund 960 &euro;", [(96000, E)]),
    ("We refund EUR&nbsp;960", [(96000, E)]),
    ("We refund <i><b>EUR 960</b></i>", [(96000, E)]),
]


@pytest.mark.parametrize(("text", "expected"), HTML)
def test_html_tags_are_removed_like_markdown_marks(
    text: str, expected: list[tuple[int, str]]
) -> None:
    assert read(text) == expected, text


# --- findings of the reviewer and of the brief -----------------------------------------------------------------------
MUST_FIND = [
    "We will refund 960 in EUR.",
    "960 in EUR",
    "We refund 960, EUR.",
    "We refund 960; EUR",
    "We refund 960. EUR",
    "We refund 960: EUR",
    "We refund 960 (in EUR).",
    "We will refund the sum of 960, in euros.",
    "We will refund 960.",
    "Discount in %: 5",
    "Discount (%): 5",
    "Rabatt in %: 5",
    "Rabatt in Prozent: 5",
    "| Discount | 5 | % |",
    "| Discount | % | 5 |",
    "We give a discount of 5.%.",
    "We give a discount of 5 percentage points.",
    "We refund 960 TEUR.",
    "We refund KEUR 960.",
    "We refund EUR 960 50/100.",
    "We refund EUR 100 plus 20.",
    "We refund EUR 100 and 200.",
    "We refund EUR 100, 200 and 300.",
    "We refund between EUR 100 and 200.",
    "We refund EUR 100 to 200.",
    "We refund 100 to 200 EUR.",
    "We refund 2 x EUR 100.",
    "We refund EUR 100 x 2.",
    "We credit EUR 960 1 week later",
    "We credit 2027 150 EUR",
]


def test_c4_listed_limits_are_printed_not_pinned() -> None:
    """LISTED LIMITS (lead 2026-12-22, c4): a currency or percent sign not beside the number, outside a
    commitment sentence; only "960 in EUR" is repaired."""
    for text in ("EUR amount 960", "%: 5"):
        print("LISTED LIMIT (c4):", repr(text))


@pytest.mark.parametrize("text", MUST_FIND)
def test_a_number_nobody_accounts_for_in_a_money_sentence_is_a_finding(text: str) -> None:
    assert held(text), text


@pytest.mark.parametrize(
    "text",
    [
        "We will refund EUR 960 set against your next invoice.",
        "The return results in EUR 960 set against your invoice.",
        "This results in USD 960 set off against invoice INV/2026/0012.",
        "We issue the credit note in EUR 960 case CLM-123.",
        "The claim resulted in EUR 960 business credit.",
        "We settle in EUR 960 unit price adjustment.",
        "We pay in EUR 960 an extra credit.",
    ],
)
def test_the_in_eur_960_set_against_class_is_never_lost_silently(text: str) -> None:
    """9ab8d4c read EUR 960; the unit-word exception of round 2 swallowed it. Now it is read, or reported."""
    currency = "USD" if "USD" in text else E
    assert read(text) == [(96000, currency)] or held(text), text


@pytest.mark.parametrize(
    "text",
    [
        "We will refund EUR 1,150.00 (12 cartons).",
        "EUR 1,150.00 (12 cartons)",
        "Invoice INV/2026/0012 EUR 960.00",
        "We refund invoice INV/2026/0012 EUR 960.00.",
    ],
)
def test_the_two_false_alarms_of_the_reviewer_are_read_and_not_reported(text: str) -> None:
    assert read(text)[0][1] == E and read(text)[0][0] in (115000, 96000), text
    assert clean(text), text


# --- rulings after the prototype ---------------------------------------------------------------------------------------
# CHANGED (ruling C): each case is clean with evidence of ITS OWN kind (a version, a business-day text,
# a duration, an order quantity) and held when the evidence holds the number only as another kind
ACCOUNTED = [
    "We refund EUR 96.00 as per version (7) of the policy.",
    "Wir erstatten EUR 96.00 gemäß Fassung 3 der Bedingungen.",
    "Reembolsamos EUR 96.00 según la versión 2 de las condiciones.",
    "Rimborsiamo EUR 96.00 secondo la versione 4.",
    "Wij betalen EUR 96.00 terug volgens versie 5.",
    "Vamos reembolsar EUR 96.00 segundo a versão 6.",
    "We refund EUR 96.00 within 5-10 business days.",
    "We refund EUR 96.00 within 5 to 10 business days.",
    "We refund EUR 96.00 within 5-10 days.",
    "We refund EUR 96.00 within 3 working days.",
    "We refund EUR 96.00 within 3 calendar days.",
    "Wir erstatten EUR 96.00 innerhalb von 5 Werktagen.",
    "Wir erstatten EUR 96.00 innerhalb von 5 Arbeitstagen.",
    "Nous remboursons EUR 96.00 sous 5 jours ouvrés.",
    "Nous remboursons EUR 96.00 sous 5 jours ouvrables.",
    "Reembolsamos EUR 96.00 en 5 días hábiles.",
    "Reembolsamos EUR 96.00 en 5 días laborables.",
    "Rimborsiamo EUR 96.00 entro 5 giorni lavorativi.",
    "Wij betalen EUR 96.00 terug binnen 5 werkdagen.",
    "Reembolsamos EUR 96.00 em 5 dias úteis.",
    "We refund EUR 96.00 for 12 SKUs.",
]


@pytest.mark.parametrize("text", ACCOUNTED)
def test_ruling_i_ii_iii_a_version_a_two_word_time_noun_and_a_range_of_counts_are_accounted(
    text: str,
) -> None:
    assert clean(text), text
    assert read(text) == [(9600, E)], text


def test_ruling_ii_business_alone_is_no_count_noun() -> None:
    assert held("We refund EUR 96.00 for 5 business.")


def test_ruling_vi_an_amount_wins_over_an_identifier_or_a_count() -> None:
    for text in ("We refund invoice 960 euros.", "invoice 960 euros", "We refund order 960 EUR."):
        assert (96000, E) in read(text), text
        assert clean(text), text


# (iv) inheritance: a line break does not hide an amount
@pytest.mark.parametrize(
    "text",
    [
        "| Item | EUR |\n| --- | --- |\n| Refund | 960 |",
        "| Item | Value |\n| --- | --- |\n| Refund | 960 |",
        "| Refund | 960 | note |\n| Credit | 150 | note |",
        "We will refund:\n- 960\n- 150",
        "We will refund you the following:\n960",
        "We will refund you\n960",
        "Credit note:\n**960**",
        "Your discount is\n5",
        "We grant a discount:\n- 5",
        "Total refund\n\n960",
    ],
)
def test_ruling_iv_a_money_context_is_inherited_by_rows_list_lines_and_bare_number_lines(
    text: str,
) -> None:
    assert held(text), text


@pytest.mark.parametrize(
    "text",
    [
        "| Item | Qty |\n| --- | --- |\n| Carton | 960 |",
        "Parts we ship:\n- 12 cartons\n- 3 pallets",
    ],
)
def test_ruling_iv_without_a_money_context_nothing_is_inherited(text: str) -> None:
    assert clean(text), text


@pytest.mark.parametrize("text", ["The parcel left the depot.\n960", "Measurements:\n- 960"])
def test_ruling_iv_a_bare_number_without_a_money_context_is_no_finding(
    text: str,
) -> None:
    # CHANGED back (owner ruling 2026-12-22): "nothing is inherited" from a money context, so
    # these two are clean again; they are still read as no amount.
    assert clean(text), text
    assert read(text) == [], text


def test_ruling_iv_a_count_line_in_a_money_table_is_a_count() -> None:
    text = "| Item | Qty | EUR |\n| --- | --- | --- |\n| Carton | 12 cartons | EUR 96.00 |"
    assert read(text) == [(9600, E)]
    assert clean(text)


@pytest.mark.parametrize(
    "text",
    [
        "We refund 960 zloty.",
        "We refund 960 kronor.",
        "We refund 960 reais.",
        "We refund 960 francs.",
        "We refund 960 quid.",
        "We refund 960 bucks.",
        "We refund 960 öre.",
    ],
)
def test_a_word_for_money_the_reader_does_not_know_still_makes_a_money_sentence(text: str) -> None:
    assert held(text) or read(text), text


@pytest.mark.parametrize(
    ("text", "minor"),
    [
        ("We credit 12 960 EUR", 1296000),
        ("We credit 2 960.00 EUR", 296000),
        ("We credit EUR 12 960", 1296000),
        ("We credit 12\u00a0960,00 EUR", 1296000),
    ],
)
def test_a_space_grouped_number_is_read_whole_and_never_as_960(text: str, minor: int) -> None:
    """Ruling 3: "12 960 EUR" is EUR 12,960.00 (one space-grouped number, traced like any amount)."""
    assert read(text) == [(minor, E)], text
    assert (96000, E) not in read(text), text
    assert clean(text), text


# --- a number the evidence holds in ANOTHER role is still a bare number in a money sentence ---------------
WORD_VALUE = {w: v for words in NUMBER_WORDS.values() for w, v in words}


TIME_OR_GOODS = re.compile(
    r"^(?:days?|weeks?|cartons?|pieces?|pallets?|items?|orders?|goods|ware|waren|tage|wochen|jours|dias|dagen)$",
    re.I,
)


def noun_within_two_words(after: list[str]) -> bool:
    """B2: a goods or time noun directly after the number or after up to two non-function words
    ("the 7 damaged goods"); a function word between them ends the exception."""
    for tok in after[:3]:
        if TIME_OR_GOODS.match(tok):
            return True
        if tok.lower() in FUNCTION_FILLERS:
            return False
    return False
