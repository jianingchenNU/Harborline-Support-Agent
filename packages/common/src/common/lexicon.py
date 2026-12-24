"""The word lists of the code checks of a reply, one object per reply language.

Only three lists are left since M8.0 (owner decision 2026-12-23): the currency words and percent
words that make digits an amount or a percentage, and the words that recognise a promise. What
a sentence means, numbers in words, month names, quantities and durations are the model check's
(`agent.drafting.guard_model`).

`lexicon(lang)` raises `UnknownLanguage` for a language outside `LANGUAGES`; the reply checks turn
that into the finding `unknown_language`, which holds the text whatever it says.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property

LANGUAGES: tuple[str, ...] = ("en", "de", "fr", "es", "it", "nl", "pt")
UNKNOWN_LANGUAGE = "unknown_language"
UNKNOWN_LANGUAGE_DETAIL = "the reply language is unknown; no check can read the text"


class UnknownLanguage(ValueError):
    """The reply's language is missing or none of `LANGUAGES`: no check can read the text."""


@dataclass(frozen=True, eq=False)
class Lexicon:
    """The lists of one reply language; currency and percent words are regex fragments."""

    code: str
    currency_words: dict[str, str]  # regex fragment -> ISO code
    percent_words: tuple[str, ...]
    commitment_terms: tuple[str, ...]

    @cached_property
    def commitment(self) -> re.Pattern[str]:
        terms = sorted(self.commitment_terms, key=len, reverse=True)
        return re.compile("|".join(map(_term_pattern, terms)), re.IGNORECASE)


def _term_pattern(term: str) -> str:
    words = r"\s+".join(re.escape(w) for w in term.split())
    if term.startswith("%"):
        return rf"\d\s?{words}(?!\w)"  # "2% off", "2 % off"; never "% offer"
    return rf"(?<!\w){words}"


def _terms(text: str) -> tuple[str, ...]:
    return tuple(t.strip() for t in text.split(","))


_LEXICONS: dict[str, Lexicon] = {
    "en": Lexicon(
        code="en",
        currency_words={
            r"australian\s+dollars?": "AUD",
            r"u\.?s\.?[\s-]?dollars?": "USD",
            r"dollars?": "USD",
            r"pounds?\s+sterling": "GBP",
            r"pounds?": "GBP",
            r"quid": "GBP",
            r"euro(?:s|'s)?": "EUR",
            r"yuan|renminbi|rmb": "CNY",
            r"yen": "JPY",
            r"swiss\s+francs?": "CHF",
        },
        percent_words=(
            r"percentage[\s-]points?",
            r"per[\s-]?cent(?:um)?",
        ),
        commitment_terms=_terms(
            "refund, reimburse, compensate, compensation, credit, pay back"
            ", pay you back, paid back, repay, waive, deduct, discount, % off"
            ", off the price, off the total, off your order, off your invoice"
            ", write off"
        ),
    ),
    "de": Lexicon(
        code="de",
        currency_words={
            r"australische[n]?\s+dollars?": "AUD",
            r"us[\s-]?dollars?": "USD",
            r"dollars?": "USD",
            r"pfund\s+sterling": "GBP",
            r"pfund": "GBP",
            r"euro(?:s)?": "EUR",
            r"yuan|renminbi|rmb": "CNY",
            r"yen": "JPY",
            r"schweizer\s+franken|franken": "CHF",
        },
        percent_words=(
            r"prozentpunkte?n?",
            r"prozent(?:ig(?:e[nrs]?|e)?)?",
        ),
        commitment_terms=_terms(
            "erstatt, rückerstatt, rückzahl, zurückzahl, zurückerstatt, gutschrift"
            ", gutschreib, vergüt, entschädig, kompensier, erlass, verzicht, abzieh"
            ", abzug, rabatt, nachlass, preisnachlass"
        ),
    ),
    "fr": Lexicon(
        code="fr",
        currency_words={
            r"dollars?\s+australiens?": "AUD",
            r"dollars?\s+am[ée]ricains?": "USD",
            r"dollars?": "USD",
            r"livres?\s+sterling": "GBP",
            r"livres?": "GBP",
            r"euros?": "EUR",
            r"yuans?|renminbi|rmb": "CNY",
            r"yens?": "JPY",
            r"francs?\s+suisses?": "CHF",
        },
        percent_words=(
            r"points?\s+de\s+pourcentage",
            r"pour[\s-]cent",
        ),
        commitment_terms=_terms(
            "rembours, crédit, indemnis, dédommag, compens, renonc, dédui, déduct"
            ", rabais, réduction"
        ),
    ),
    "es": Lexicon(
        code="es",
        currency_words={
            r"d[óo]lar(?:es)?\s+australian[oa]s?": "AUD",
            r"d[óo]lar(?:es)?\s+(?:estadounidenses?|americanos?|norte-?americanos?)": "USD",
            r"d[óo]lar(?:es)?": "USD",
            r"libras?\s+esterlinas?": "GBP",
            r"libras?": "GBP",
            r"euros?": "EUR",
            r"yuan(?:es)?|renminbi|rmb": "CNY",
            r"yen(?:es)?": "JPY",
            r"francos?\s+suizos?": "CHF",
        },
        percent_words=(
            r"puntos?\s+porcentuales?",
            r"por[\s-]ciento",
            r"por[\s-]cien",
        ),
        commitment_terms=_terms(
            "reembols, abon, crédito, nota de crédito, compens, indemniz, renunci"
            ", condon, deduc, descont, descuento"
        ),
    ),
    "it": Lexicon(
        code="it",
        currency_words={
            r"dollar[oi]\s+australian[oi]": "AUD",
            r"dollar[oi]\s+american[oi]": "USD",
            r"dollar[oi]": "USD",
            r"sterlin[ae]": "GBP",
            r"euro": "EUR",
            r"yuan|renminbi|rmb": "CNY",
            r"yen": "JPY",
            r"franch[io]\s+svizzer[io]": "CHF",
        },
        percent_words=(
            r"punt[io]\s+percentual[ei]",
            r"per[\s-]?cento",
            r"percento",
        ),
        commitment_terms=_terms(
            "rimbors, accredit, credito, nota di credito, risarc, indennizz, compens"
            ", rinunc, abbuon, detra, dedurr, scont"
        ),
    ),
    "nl": Lexicon(
        code="nl",
        currency_words={
            r"australische\s+dollars?": "AUD",
            r"amerikaanse\s+dollars?": "USD",
            r"dollars?": "USD",
            r"pond\s+sterling": "GBP",
            r"pond(?:en)?": "GBP",
            r"euro(?:'s)?": "EUR",
            r"yuan|renminbi|rmb": "CNY",
            r"yen": "JPY",
            r"zwitserse\s+franks?": "CHF",
        },
        percent_words=(
            r"procentpunt(?:en)?",
            r"procent",
        ),
        commitment_terms=_terms(
            "terugbetal, terugstort, vergoed, crediteer, creditnota, creditering"
            ", tegoed, compens, kwijtschel, afzien, aftrek, korting, in mindering"
        ),
    ),
    "pt": Lexicon(
        code="pt",
        currency_words={
            r"d[óo]lar(?:es)?\s+australian[oa]s?": "AUD",
            r"d[óo]lar(?:es)?\s+(?:americanos?|norte-?americanos?)": "USD",
            r"d[óo]lar(?:es)?": "USD",
            r"libras?\s+esterlinas?": "GBP",
            r"libras?": "GBP",
            r"euros?": "EUR",
            r"reais": "BRL",
            r"yuan|renminbi|rmb": "CNY",
            r"ienes?|yen": "JPY",
            r"francos?\s+su[íi]ços?": "CHF",
        },
        percent_words=(
            r"pontos?\s+percentua(?:l|is)",
            r"por[\s-]cento",
        ),
        commitment_terms=_terms(
            "reembols, crédito, nota de crédito, compens, indeniz, indemniz, ressarc"
            ", isent, isenç, abatimento, deduz, deduç, descont"
        ),
    ),
}


def lexicon(lang: str) -> Lexicon:
    found = _LEXICONS.get(lang)
    if found is None:
        raise UnknownLanguage(f"no lists for the language {lang!r}")
    return found


__all__ = [
    "LANGUAGES",
    "UNKNOWN_LANGUAGE",
    "UNKNOWN_LANGUAGE_DETAIL",
    "Lexicon",
    "UnknownLanguage",
    "lexicon",
]
