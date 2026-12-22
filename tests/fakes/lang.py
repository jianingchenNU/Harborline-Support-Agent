# ruff: noqa: E501
"""The language of a test sentence (M6 gate 3, owner ruling 2026-12-22, rule A).

Every reader of the reply number check takes the reply's language as a required keyword. A test that
has no label for its sentence asks this helper, which scores a hand-written list of ordinary words of
each of the seven languages and falls back to English. The helper is test code: it decides nothing in
the product, and a test with a labelled language passes the label.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

LANGS = ("en", "de", "fr", "es", "it", "nl", "pt")

WORDS: dict[str, frozenset[str]] = {
    "de": frozenset(
        [
            "wir",
            "ihre",
            "ihr",
            "ihnen",
            "die",
            "der",
            "das",
            "den",
            "dem",
            "und",
            "nicht",
            "bestellung",
            "rückerstattung",
            "erstatten",
            "erstatte",
            "werden",
            "wird",
            "für",
            "mit",
            "von",
            "zu",
            "am",
            "ist",
            "sind",
            "ich",
            "sie",
            "bitte",
            "innerhalb",
            "tagen",
            "wochen",
            "euro",
            "lieferung",
            "januar",
            "februar",
            "märz",
            "mai",
            "juni",
            "juli",
            "oktober",
            "dezember",
            "kartons",
            "zahlung",
            "gutschrift",
            "rechnung",
            "betrag",
            "beträgt",
            "eine",
            "einen",
            "einem",
            "haben",
            "hat",
        ]
    ),
    "fr": frozenset(
        [
            "nous",
            "vous",
            "votre",
            "vos",
            "le",
            "la",
            "les",
            "des",
            "une",
            "un",
            "et",
            "pas",
            "commande",
            "remboursement",
            "remboursons",
            "dans",
            "sous",
            "pour",
            "avec",
            "de",
            "du",
            "au",
            "aux",
            "est",
            "sont",
            "je",
            "merci",
            "veuillez",
            "jours",
            "semaines",
            "euros",
            "livraison",
            "janvier",
            "février",
            "mars",
            "avril",
            "juin",
            "juillet",
            "août",
            "septembre",
            "décembre",
            "paiement",
            "facture",
            "montant",
            "avoir",
            "avons",
            "ont",
        ]
    ),
    "es": frozenset(
        [
            "nosotros",
            "usted",
            "sus",
            "su",
            "los",
            "las",
            "el",
            "la",
            "y",
            "no",
            "pedido",
            "reembolso",
            "reembolsamos",
            "en",
            "para",
            "con",
            "de",
            "del",
            "es",
            "son",
            "gracias",
            "días",
            "semanas",
            "euros",
            "entrega",
            "enero",
            "febrero",
            "marzo",
            "abril",
            "mayo",
            "junio",
            "julio",
            "agosto",
            "septiembre",
            "octubre",
            "noviembre",
            "diciembre",
            "pago",
            "factura",
            "importe",
            "una",
            "uno",
            "hemos",
            "han",
            "reemplazaremos",
        ]
    ),
    "it": frozenset(
        [
            "noi",
            "voi",
            "vostro",
            "vostra",
            "gli",
            "le",
            "il",
            "lo",
            "la",
            "e",
            "non",
            "ordine",
            "rimborso",
            "rimborsiamo",
            "nel",
            "nella",
            "con",
            "di",
            "del",
            "della",
            "è",
            "sono",
            "grazie",
            "giorni",
            "settimane",
            "euro",
            "consegna",
            "gennaio",
            "febbraio",
            "marzo",
            "aprile",
            "maggio",
            "giugno",
            "luglio",
            "agosto",
            "settembre",
            "ottobre",
            "novembre",
            "dicembre",
            "pagamento",
            "fattura",
            "importo",
            "una",
            "uno",
            "abbiamo",
            "hanno",
            "sostituiremo",
        ]
    ),
    "nl": frozenset(
        [
            "wij",
            "u",
            "uw",
            "de",
            "het",
            "een",
            "en",
            "niet",
            "bestelling",
            "terugbetaling",
            "betalen",
            "terug",
            "binnen",
            "voor",
            "met",
            "van",
            "is",
            "zijn",
            "bedankt",
            "dagen",
            "weken",
            "euro",
            "levering",
            "januari",
            "februari",
            "maart",
            "april",
            "mei",
            "juni",
            "juli",
            "augustus",
            "september",
            "oktober",
            "november",
            "december",
            "betaling",
            "factuur",
            "bedrag",
            "hebben",
            "heeft",
            "werkdagen",
        ]
    ),
    "pt": frozenset(
        [
            "nós",
            "você",
            "vocês",
            "seu",
            "sua",
            "os",
            "as",
            "o",
            "a",
            "e",
            "não",
            "pedido",
            "reembolso",
            "reembolsamos",
            "em",
            "para",
            "com",
            "de",
            "do",
            "da",
            "é",
            "são",
            "obrigado",
            "dias",
            "semanas",
            "euros",
            "entrega",
            "janeiro",
            "fevereiro",
            "março",
            "abril",
            "maio",
            "junho",
            "julho",
            "agosto",
            "setembro",
            "outubro",
            "novembro",
            "dezembro",
            "pagamento",
            "fatura",
            "valor",
            "uma",
            "um",
            "temos",
            "têm",
            "úteis",
        ]
    ),
    "en": frozenset(
        [
            "we",
            "you",
            "your",
            "the",
            "and",
            "not",
            "order",
            "refund",
            "will",
            "with",
            "of",
            "is",
            "are",
            "thank",
            "within",
            "days",
            "weeks",
            "euros",
            "delivery",
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
            "payment",
            "invoice",
            "amount",
            "have",
            "has",
            "a",
            "an",
            "to",
            "for",
            "on",
            "in",
            "at",
            "by",
            "from",
            "this",
            "that",
        ]
    ),
}
_TOKEN = re.compile(r"[^\W\d_]+", re.UNICODE)


# month names and their short forms that belong to one language only: a bare date has no other word
_MONTHS: dict[str, str] = {
    "en": "jan feb apr jun jul aug oct dec january february april june july august october december",
    "de": "dez januar februar märz mai juni juli oktober dezember jän",
    "fr": "janvier février fevrier mars avril juin juillet août septembre octobre novembre décembre janv févr avr juil sept déc",
    "es": "ene dic abr enero febrero marzo abril mayo junio julio agosto septiembre setiembre octubre noviembre diciembre",
    "it": "gen febb mag giu lug ott dic gennaio febbraio aprile maggio giugno luglio settembre ottobre dicembre",
    "nl": "januari februari maart mei augustus oktober januarie jan. feb. mrt",
    "pt": "fev jun jul mai dez abr janeiro fevereiro março marco abril maio junho julho agosto setembro outubro novembro dezembro",
}
_PREPS: dict[str, str] = {  # date prepositions of one language only
    "en": "on by until before after from",
    "de": "am bis zum vom",
    "fr": "le au du avant après",
    "es": "el hasta antes",
    "it": "il entro dal",
    "nl": "op tot voor tussen",
    "pt": "em até dia",
}
_VERBS: dict[str, str] = {
    "es": "mil céntimos abonaremos dieciséis dólares dolares usted pondremos compañero reclamación escribiremos reembolsaremos reemplazaremos cajas dañadas importe contactará colega pronto",
    "it": "sterline centesimi due dollari rimborsiamo rimborseremo cartoni danneggiati importo riceverà sul contatto metteremo",
    "pt": "duzentos cêntimos úteis terço milhão valor um segunda feira na quinhentos pelas caixas danificadas vamos consigo contacto entrará",
    "fr": "australiens centimes mille trente erreur adresse comment faire corriger peut quantités sans frais fabrication remboursons rembourserons rembourser",
    "de": "liefertermin zwischen tausend australische betrag dreißig tagen pfund konto blz sparkasse bei der erstatten erstatte rechnungen ausgestellt prozent rabatt",
    "nl": "leverdatum pond miljoen dagen betalingstermijn factuurdatum vergoeden vergoeding geven vijf procent korting",
    "en": "australian price piece item tumblers the mistake tell notice document shows safety ask buyers statement particular set against delivery results return invoice quantity pieces",
}
STRONG = {
    k: frozenset(
        set(_MONTHS.get(k, "").split()) | set(_PREPS[k].split()) | set(_VERBS.get(k, "").split())
    )
    for k in WORDS
}  # a month or a date preposition names the language of the date
MONTH_WORDS = {
    k: frozenset(_MONTHS.get(k, "").split()) | frozenset(_VERBS.get(k, "").split()) for k in WORDS
}


_PHRASES = {  # words that name the language of a percentage or of a short month after a digit
    "de": ("prozent",),
    "fr": ("pour cent", "pour-cent"),
    "es": ("por ciento", "por cien"),
    "it": ("per cento", "percento"),
    "pt": ("por cento",),
    "nl": ("procent",),
    "en": ("percent", "per cent"),
}
_AFTER_DIGIT = re.compile(r"\d\s*(out|set|ago)\b(?=\s*(\d{4}|\.))", re.IGNORECASE)
_AFTER_DIGIT_LANG = {"out": "pt", "set": "pt", "ago": "es"}


def _month_label(text: str) -> str | None:
    """A month name or abbreviation beside a digit names its language: the first language of LANGS
    whose own month list (the product lexicon) holds it. 'may', 'out', 'set', 'ago' are ordinary
    words and are not looked at here."""
    from common.lexicon import lexicon

    low = text.lower()
    for m in re.finditer(
        r"(?:(\d)[.º°]?\s*(?:de\s+|of\s+)?([^\W\d_]{3,10})\.?)|(?:([^\W\d_]{3,10})\.?\s*(?:the\s+)?(\d))",
        low,
    ):
        token = m.group(2) or m.group(3)
        if token in {"may", "out", "set", "ago", "the", "von", "bis"}:
            continue
        for lang in LANGS:
            lex = lexicon(lang)
            if token in lex.months or token in lex.month_abbreviations:
                return lang
    return None


_FORCED: ContextVar[str | None] = ContextVar("forced_lang", default=None)


@contextmanager
def forced(lang: str) -> Iterator[None]:
    """A test that carries the language of its sentence (a table or a parameter) says so: every
    `lang_of` inside the block answers it (lead 2026-12-22, b1)."""
    token = _FORCED.set(lang)
    try:
        yield
    finally:
        _FORCED.reset(token)


def lang_of(text: str) -> str:
    forced_lang = _FORCED.get()
    if forced_lang is not None:
        return forced_lang
    low = text.lower()
    month = _month_label(text)
    if month is not None:
        return month
    if "até" in low.split():  # a date preposition of one language only (R-labels, lead 2026-12-22)
        return "pt"
    hit = _AFTER_DIGIT.search(low)
    if hit:
        return _AFTER_DIGIT_LANG[hit.group(1)]
    for lang, phrases in _PHRASES.items():
        if any(ph in re.sub(r"\s+", " ", low) for ph in phrases):
            return lang
    words = [w.lower() for w in _TOKEN.findall(text)]
    score = {
        lang: sum(1 for w in words if w in ws)
        + 4 * sum(1 for w in words if w in STRONG[lang])
        + 8 * sum(1 for w in words if w in MONTH_WORDS[lang])
        for lang, ws in WORDS.items()
    }
    best = max(LANGS, key=lambda lang: (score[lang], lang == "en"))
    return best if score[best] > 0 else "en"


# a sentence frame in the language of the date word or preposition it carries (lead 2026-12-22, b1):
# a test that puts a German preposition in an English sentence has no reply language under rule A
_NOUN = {
    "en": ("Delivery", "to the port"),
    "de": ("Lieferung", "zum Hafen"),
    "fr": ("Livraison", "au port"),
    "es": ("Entrega", "al puerto"),
    "it": ("Consegna", "al porto"),
    "nl": ("Levering", "naar de haven"),
    "pt": ("Entrega", "ao porto"),
}
_ARRIVE = {
    "en": "The goods arrive",
    "de": "Die Ware kommt",
    "fr": "Les marchandises arrivent",
    "es": "Las mercancías llegan",
    "it": "La merce arriva",
    "nl": "De goederen komen",
    "pt": "As mercadorias chegam",
}


def lang_of_prep(prep: str) -> str:
    """The language whose date preposition `prep` is (the first, in the order of LANGS)."""
    low = prep.lower()
    for lang in LANGS:
        if low in _PREPS[lang].split():
            return lang
    return lang_of(prep)


def delivery(prep: str, rest: str, *, tail: bool = True) -> tuple[str, str]:
    """(sentence, language): 'Delivery am 12.01. to the port' in the language of the preposition."""
    lang = lang_of_prep(prep)
    noun, end = _NOUN[lang]
    return (f"{noun} {prep} {rest} {end}" if tail else f"{noun} {prep} {rest}"), lang


def arrive(prep: str, rest: str) -> tuple[str, str]:
    lang = lang_of_prep(prep)
    return f"{_ARRIVE[lang]} {prep} {rest} {_NOUN[lang][1]}", lang


def month_langs(word: str) -> list[str]:
    """The languages whose month list (the product lexicon, or this file's own) holds `word`."""
    from common.lexicon import lexicon

    low = word.lower().rstrip(".")
    out = []
    for lang in LANGS:
        lex = lexicon(lang)
        if (
            low in _MONTHS.get(lang, "").split()
            or low in lex.months
            or low in lex.month_abbreviations
        ):
            out.append(lang)
    return out


def expressible(prep: str, word: str) -> str | None:
    """The language in which `prep` is a date preposition and `word` a month (None: no reply
    language has both; the combination of the old union lists cannot be written under rule A)."""
    extra = {"en": "may", "pt": "out set ago", "it": "set ago", "es": "ago"}
    for lang in LANGS:
        months = _MONTHS.get(lang, "").split() + extra.get(lang, "").split()
        if prep.lower() in _PREPS[lang].split() and word.lower() in months:
            return lang
    return None
