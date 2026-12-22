"""The word lists of the reply number check, ONE object per reply language (owner ruling
2026-12-22, rule A).

The reply's language is decided by code (the draft's `language`). Every reader of amounts,
percentages, dates and commitment wording (`common.money_text`, `common.written_dates`,
`common.written.is_commitment_sentence`, `common.reply_numbers`) takes it as the required keyword
`lang` and reads only the lists of `lexicon(lang)`: its number words, month names, commitment
words, currency words, percent words and the small word lists the readers need beside them.
No code path reads a union of the languages. Words of another language are never numbers, months
or currencies; a sentence written in another language is a finding of the language check
(`agent.drafting.checks.language_findings`), not of the number check.

Global, the same for every language: currency codes and signs (`common.written.SIGN_CURRENCIES`,
ISO codes), the multiplier abbreviations ("k", "bn", "Mio"), the percent abbreviations ("pct",
"p.c."), the unit abbreviations ("kg", "pcs", "TEU") and the country stems that qualify a generic
currency word ("Canadian dollars": the currency is not read). They are symbols and abbreviations,
not words of one language, and each of them only ever makes a text harder to pass.

`lexicon(lang)` raises `UnknownLanguage` for a language outside `LANGUAGES`; the reply checks turn
that into the finding `unknown_language`, which holds the text whatever it says.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property, lru_cache

from common.number_words import JOINERS_OF
from common.number_words import LANGUAGES as _NUMBER_LANGUAGES

LANGUAGES: tuple[str, ...] = ("en", "de", "fr", "es", "it", "nl", "pt")
if set(LANGUAGES) != set(_NUMBER_LANGUAGES):  # pragma: no cover - a table is missing
    raise RuntimeError("the lexicons and the number words cover other languages")
UNKNOWN_LANGUAGE = "unknown_language"
UNKNOWN_LANGUAGE_DETAIL = "the reply language is unknown; no check can read the text"


class UnknownLanguage(ValueError):
    """The reply's language is missing or none of `LANGUAGES`: no check can read the text."""


# --- global: abbreviations and symbols ---------------------------------------------------------
GLOBAL_MULTIPLIERS = frozenset({"k", "m", "mn", "mm", "b", "bn", "mio", "mios", "mrd", "mill"})
GLOBAL_PERCENT = (r"pct", r"p\.\s?c\.", r"(?P<pc>pc)")
# c8 (lead, 2026-12-22): the crown currencies ("960 Danish kroner") are held like "kr"
GLOBAL_UNREADABLE_CURRENCY = (
    r"kr",
    r"kron(?:er|or|en|e|a|ur)",
    r"sfr",
    r"rs",
    r"z[łl]",
    r"k[čc]",
    r"cts?",
)
GLOBAL_UNITS = frozenset(
    {"pcs", "sku", "skus", "kg", "kgs", "lb", "lbs", "cbm", "teu", "feu", "cm", "km", "stk",
     "kilo", "kilos"}
)  # fmt: skip
GLOBAL_ID_LABELS = frozenset({"sku", "po", "no", "nr", "ref", "art", "container", "ticket"})
GLOBAL_WEIGHT = frozenset({"lb", "lbs"})
# a qualifying stem beside a generic currency word means another currency (never read)
QUALIFIER = re.compile(
    r"(?:canad|kanad|zeal|zeel|zél|zel|neuseel|hong|kong|singap|mexic|jamaic|taiwan|namib|"
    r"fiji|brunei|baham|barbad|belize|bermud|guyan|surinam|trinidad|carib|zimbab|liberi|egypt|"
    r"ägypt|leban|liban|syri|sudan|irish|irland|cypr|gibraltar|falkland|dan|dän|norw|norv|"
    r"norueg|swed|schwed|suéd|suec|sved|czech|tschech|tchèq|icel|island|hungar|ungar|hongr|"
    r"polish|poln|polon|turk|türk|brazil|brasil|chile|argent|colomb|philipp|filip|cuba|"
    r"belg|luxemb|lux|french|franz|franç|westafr|central|cfa|pacific|hk|nz)",
    re.IGNORECASE,
)


@dataclass(frozen=True, eq=False)
class Lexicon:
    """The lists of one reply language. Words are lower case; `currency_words`,
    `unreadable_currency_words`, `pound_words`, `generic_currency` and `percent_words` are
    regex fragments matched in any case."""

    code: str
    currency_words: dict[str, str]  # regex fragment -> ISO code
    unreadable_currency_words: tuple[str, ...]  # sub-units, "francs": the currency is not read
    pound_words: tuple[str, ...]  # a pound word is a weight beside a weight word
    weight_words: frozenset[str]
    generic_currency: tuple[str, ...]  # currency words several currencies share
    multiplier_words: frozenset[str]
    percent_words: tuple[str, ...]
    amount_range_words: frozenset[str]  # "EUR 100 to 200": a range, reported
    articles: frozenset[str]  # number words that are articles too ("one", "ein", "un")
    payment_prepositions: frozenset[str]  # "payment in USD 30 days after"
    time_nouns: frozenset[str]
    two_word_time_nouns: dict[str, frozenset[str]]
    count_nouns: frozenset[str]  # goods and counts
    amount_nouns: frozenset[str]  # a table column of money ("Amount", "Betrag")
    id_labels: frozenset[str]
    months: dict[str, int]
    month_abbreviations: dict[str, int]
    ambiguous_abbreviations: frozenset[str]  # a month that is an ordinary word too ("may")
    date_prepositions: frozenset[str]
    date_glue: frozenset[str]  # "12 of January", "12 de enero"
    day_suffixes: frozenset[str]  # "12th", "1er", "12°"
    date_range_words: frozenset[str]
    period_words: frozenset[str]  # "in", "within", "end": a month-year after one is reported
    part_words: frozenset[str]  # "12 of 15 cartons": the first number is part of the count
    clock_words: tuple[str, ...]  # "2 pm", "14 Uhr": a time of day
    weekdays: frozenset[str]  # "Monday 12.01.": a day and month after one is a date
    date_labels: tuple[str, ...]  # "Delivery date: 12-01", "ETA 12/01" (regex fragments)
    # the date prepositions that only join the second half of a pair ("and", "to", "und", "au",
    # "a"): a digit day and month after one is a date only directly after a date read before it
    # (lead, 2026-12-22: "pallets 1/2 and 2/2" is no date, "from 12-01 to 14-01" is two)
    # "au" and "tot" stay openers: 19025ce read "au 12.01." and "tot 12.01." (yardstick P)
    date_joiners: frozenset[str]
    commitment_terms: tuple[str, ...]

    @cached_property
    def joiners(self) -> frozenset[str]:
        return JOINERS_OF[self.code]

    @cached_property
    def multipliers(self) -> frozenset[str]:
        return GLOBAL_MULTIPLIERS | self.multiplier_words

    @cached_property
    def unit_words(self) -> frozenset[str]:
        """A digit number directly before one counts goods or time (accounted, not checked)."""
        return self.time_nouns | self.count_nouns | GLOBAL_UNITS

    @cached_property
    def labels(self) -> frozenset[str]:
        return self.id_labels | GLOBAL_ID_LABELS

    @cached_property
    def weights(self) -> frozenset[str]:
        return self.weight_words | GLOBAL_WEIGHT

    @cached_property
    def month_of(self) -> dict[str, int]:
        """Every month name and abbreviation of the language -> month number."""
        out = dict(self.months)
        for name, month in self.month_abbreviations.items():
            out.setdefault(name, month)
        return out

    @cached_property
    def currency_phrase(self) -> re.Pattern[str]:
        words = sorted(self.currency_words, key=len, reverse=True)
        return re.compile(
            "(?:"
            + "|".join(f"(?P<c{i}>{w})" for i, w in enumerate(words))
            + "|(?P<unknown>"
            + "|".join((*self.unreadable_currency_words, *GLOBAL_UNREADABLE_CURRENCY))
            + "))(?![^\\W\\d_])",
            re.IGNORECASE,
        )

    @cached_property
    def currency_codes(self) -> list[str]:
        return [self.currency_words[w] for w in sorted(self.currency_words, key=len, reverse=True)]

    @cached_property
    def pound_word(self) -> re.Pattern[str] | None:
        if not self.pound_words:
            return None
        return re.compile("(?:" + "|".join(self.pound_words) + ")", re.IGNORECASE)

    @cached_property
    def generic_currency_word(self) -> re.Pattern[str]:
        return re.compile("(?:" + "|".join(self.generic_currency) + ")", re.IGNORECASE)

    @cached_property
    def percent_phrase(self) -> re.Pattern[str]:
        return re.compile(
            "(?:" + "|".join((*self.percent_words, *GLOBAL_PERCENT)) + r")(?![^\W\d_])",
            re.IGNORECASE,
        )

    @cached_property
    def commitment(self) -> re.Pattern[str]:
        return re.compile(
            "|".join(
                _term_pattern(t) for t in sorted(self.commitment_terms, key=len, reverse=True)
            ),
            re.IGNORECASE,
        )


def _term_pattern(term: str) -> str:
    words = r"\s+".join(re.escape(w) for w in term.split())
    if term.startswith("%"):
        return rf"\d\s?{words}(?!\w)"  # "2% off", "2 % off"; never "% offer"
    return rf"(?<!\w){words}"


def _months(text: str) -> dict[str, int]:
    """Twelve slots in month order, separated by blanks; a slot holds one or more spellings
    separated by "|", or "-" for none."""
    slots = text.split()
    if len(slots) != 12:  # pragma: no cover - a table is wrong
        raise ValueError("twelve months")
    return {
        name: month
        for month, slot in enumerate(slots, start=1)
        for name in slot.split("|")
        if name != "-"
    }


_abbr = _months


def _terms(text: str) -> tuple[str, ...]:
    return tuple(t.strip() for t in text.split(","))


def _r(text: str) -> tuple[str, ...]:
    """Regex fragments separated by blanks."""
    return tuple(text.split())


def _w(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Owner ruling on the M6.2b commitments check (2026-12-20): commitment wording is a code lexicon,
# no model. A term matches case-insensitively at a word start ("rembours" matches "rembourser"); a
# term that starts with "%" matches only after a number ("2% off"), and a phrase matches with any
# blanks between its words. Known limit (recorded): a promise worded without any of these terms
# is not caught here; the Haiku check and, for money actions, the approver are the layers behind it.
_EN = Lexicon(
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
    unreadable_currency_words=_r("cents? pence penny pennies francs? bucks? rupees? rand"),
    pound_words=(r"pounds?",),
    weight_words=_w("weigh weighs weighed weighing weight weights"),
    generic_currency=(r"dollars?", r"pounds?", r"francs?"),
    multiplier_words=_w("thousand thousands million millions billion billions grand lakh crore"),
    percent_words=(r"percentage[\s-]points?", r"per[\s-]?cent(?:um)?"),
    amount_range_words=_w("to till through"),
    articles=_w("one"),
    payment_prepositions=_w("in"),
    time_nouns=_w("day days week weeks month months year years hour hours minute minutes"),
    two_word_time_nouns={
        "business": frozenset({"day", "days"}),
        "working": frozenset({"day", "days"}),
        "calendar": frozenset({"day", "days"}),
    },
    count_nouns=_w(
        "carton cartons pallet pallets box boxes piece pieces crate crates parcel parcels package"
        " packages container containers bag bags roll rolls drum drums bottle bottles item items"
        " order orders shipment shipments sample samples tonne tonnes"
    ),
    amount_nouns=_w(
        "amount amounts price prices cost costs expense expenses fee fees rate rates tariff"
        " tariffs charge charges value values worth credit credits refund refunds discount"
        " discounts rebate rebates balance balances total totals sum sums payment payments"
        " surcharge surcharges deposit deposits"
    ),
    id_labels=_w("article item order invoice claim number reference code version"),
    months=_months(
        "january february march april may june july august september october november december"
    ),
    month_abbreviations=_abbr("jan feb mar apr - jun jul aug sep|sept oct nov dec"),
    ambiguous_abbreviations=_w("may"),
    date_prepositions=_w(
        "on by until till before after from between and to latest"
    ),  # R1 (lead, 2026-12-22): words before both dates of a pair
    date_glue=_w("of the"),
    day_suffixes=_w("st nd rd th"),
    date_range_words=_w("to and or till through"),
    period_words=_w("in within end"),
    part_words=_w("of"),
    clock_words=("a.m.", "p.m.", "am", "pm"),
    weekdays=_w(
        "monday tuesday wednesday thursday friday saturday sunday "
        "mon tue tues wed thu thur thurs fri sat sun"
    ),
    date_joiners=_w("and to"),
    date_labels=(
        r"delivery date",
        r"due date",
        r"arrival date",
        r"shipping date",
        r"dispatch date",
        r"date",
        r"eta",
        r"etd",
        r"arrival",
        r"delivery",
    ),
    commitment_terms=_terms(
        "refund, reimburse, compensate, compensation, credit, pay back, pay you back"
        ", paid back, repay, waive, deduct, discount, % off, off the price, off the total"
        ", off your order, off your invoice, write off"
    ),
)

_DE = Lexicon(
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
    unreadable_currency_words=_r("cents? rappen francs?"),
    pound_words=(r"pfund",),
    weight_words=_w("gewicht wiegt wiegen"),
    generic_currency=(r"dollars?", r"pfund", r"franken"),
    multiplier_words=_w("tausend million millionen milliarde milliarden"),
    percent_words=(r"prozentpunkte?n?", r"prozent(?:ig(?:e[nrs]?|e)?)?"),
    amount_range_words=_w("bis"),
    articles=_w("ein eine einen"),
    payment_prepositions=_w("in"),
    time_nouns=_w(
        "tag tage tagen woche wochen monat monate monaten jahr jahre jahren stunde stunden"
        " werktag werktage werktagen arbeitstag arbeitstage arbeitstagen minute minuten"
    ),
    two_word_time_nouns={},
    count_nouns=_w(
        "karton kartons palette paletten stück kiste kisten paket pakete sendung sendungen muster"
        " flasche flaschen rolle rollen sack säcke"
    ),
    amount_nouns=_w(
        "betrag beträge betraege preis preise kosten ausgabe ausgaben gebühr gebühren gebuehr"
        " gebuehren raten tarif tarife entgelt entgelte wert werte gutschrift gutschriften kredit"
        " kredite erstattung erstattungen rückerstattung rückerstattungen rabatt rabatte nachlass"
        " saldo salden summe summen gesamtbetrag gesamtpreis zahlung zahlungen aufpreis"
    ),
    id_labels=_w("artikel bestellung rechnung auftrag nummer fassung lieferschein version"),
    months=_months(
        "januar|jänner|jaenner februar märz|maerz april mai juni juli august september"
        " oktober november dezember"
    ),
    month_abbreviations=_abbr("jan feb mär|mrz apr - jun jul aug sep|sept okt nov dez"),
    ambiguous_abbreviations=frozenset(),
    date_prepositions=_w(
        "am bis zum vom ab zwischen und dem nach spätestens"
    ),  # R1 (lead, 2026-12-22): words before both dates of a pair
    date_glue=frozenset(),
    day_suffixes=frozenset(),
    date_range_words=_w("bis und"),
    period_words=_w("in ende"),
    part_words=_w("von"),
    clock_words=("uhr",),
    weekdays=_w(
        "montag dienstag mittwoch donnerstag freitag samstag sonnabend sonntag mo di mi do fr sa so"
    ),
    date_joiners=_w("und"),
    date_labels=(
        r"liefertermin",
        r"lieferdatum",
        r"ankunft",
        r"versanddatum",
        r"fälligkeit",
        r"fällig",
        r"datum",
        r"termin",
        r"eta",
        r"etd",
    ),
    commitment_terms=_terms(
        "erstatt, rückerstatt, rückzahl, zurückzahl, zurückerstatt, gutschrift"
        ", gutschreib, vergüt, entschädig, kompensier, erlass, verzicht, abzieh, abzug"
        ", rabatt, nachlass, preisnachlass"
    ),
)

_FR = Lexicon(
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
    unreadable_currency_words=_r("centimes? francs?"),  # "cent(s)" is a hundred in French
    pound_words=(r"livres?",),
    weight_words=_w("poids pèse pesant"),
    generic_currency=(r"dollars?", r"livres?", r"francs?"),
    multiplier_words=_w("mille milliers millier million millions milliard milliards"),
    percent_words=(r"points?\s+de\s+pourcentage", r"pour[\s-]cent"),
    amount_range_words=_w("à"),
    articles=_w("un une"),
    payment_prepositions=_w("en"),
    time_nouns=_w(
        "jour jours semaine semaines mois an ans année années heure heures minute minutes"
    ),
    two_word_time_nouns={},
    count_nouns=_w(
        "colis palette palettes carton cartons pièce pièces caisse caisses échantillon"
        " échantillons commande commandes boîte boîtes bouteille bouteilles article articles"
    ),
    amount_nouns=_w(
        "montant montants prix coût coûts cout couts dépense dépenses frais taux tarif tarifs"
        " valeur valeurs crédit crédits remboursement remboursements remise remises rabais solde"
        " soldes total totaux somme sommes paiement paiements versement versements"
    ),
    id_labels=_w("article commande facture réf numéro numero code version"),
    months=_months(
        "janvier février|fevrier mars avril mai juin juillet août|aout septembre octobre"
        " novembre décembre|decembre"
    ),
    month_abbreviations=_abbr("janv févr|fevr|fév|fev - avr - - juil - sept oct nov déc|dec"),
    ambiguous_abbreviations=frozenset(),
    date_prepositions=_w(
        "le au du avant après entre et dès"
    ),  # R1 (lead, 2026-12-22): words before both dates of a pair
    date_glue=frozenset(),
    day_suffixes=_w("er"),
    date_range_words=_w("à au et"),
    period_words=_w("en fin"),
    part_words=_w("sur"),
    clock_words=("h",),
    weekdays=_w("lundi mardi mercredi jeudi vendredi samedi dimanche"),
    date_joiners=_w("et"),
    date_labels=(
        r"date de livraison",
        r"date d'arrivée",
        r"date d'expédition",
        r"échéance",
        r"date",
        r"livraison",
        r"eta",
        r"etd",
    ),
    commitment_terms=_terms(
        "rembours, crédit, indemnis, dédommag, compens, renonc, dédui, déduct, rabais, réduction"
    ),
)

_ES = Lexicon(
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
    unreadable_currency_words=_r("c[ée]ntimos? centavos? francos?"),
    pound_words=(r"libras?",),
    weight_words=_w("peso pesa pesan"),
    generic_currency=(r"d[óo]lar(?:es)?", r"libras?", r"francos?"),
    multiplier_words=_w("mil millón millon millones"),
    percent_words=(r"puntos?\s+porcentuales?", r"por[\s-]ciento", r"por[\s-]cien"),
    amount_range_words=_w("a hasta"),
    articles=_w("un una uno"),
    payment_prepositions=_w("en"),
    time_nouns=_w("día días dia dias semana semanas mes meses año años hora horas minuto minutos"),
    two_word_time_nouns={},
    count_nouns=_w(
        "caja cajas palé palés palet palets pieza piezas bulto bultos muestra muestras pedido"
        " pedidos cartón cartones botella botellas unidad unidades artículo artículos"
    ),
    amount_nouns=_w(
        "importe importes monto montos precio precios coste costes costo costos gasto gastos"
        " tarifa tarifas tasa tasas cargo cargos valor valores crédito créditos reembolso"
        " reembolsos devolución devoluciones descuento descuentos saldo saldos total totales"
        " suma sumas pago pagos"
    ),
    id_labels=_w("pedido factura artículo articulo versión número numero código"),
    months=_months(
        "enero febrero marzo abril mayo junio julio agosto septiembre|setiembre octubre"
        " noviembre diciembre"
    ),
    month_abbreviations=_abbr("ene feb mar abr - jun jul ago sep|sept|set oct nov dic"),
    ambiguous_abbreviations=frozenset(),
    date_prepositions=_w(
        "el hasta antes del al de a entre desde y"
    ),  # R1 (lead, 2026-12-22): words before both dates of a pair
    date_glue=_w("de del"),
    day_suffixes=_w("o a °"),
    date_range_words=_w("y a al"),
    period_words=_w("en fin"),
    part_words=_w("de"),
    clock_words=("h",),
    weekdays=_w("lunes martes miércoles jueves viernes sábado domingo"),
    date_joiners=_w("al a y"),
    date_labels=(
        r"fecha de entrega",
        r"fecha de llegada",
        r"fecha de envío",
        r"vencimiento",
        r"fecha",
        r"entrega",
        r"eta",
        r"etd",
    ),
    commitment_terms=_terms(
        "reembols, abon, crédito, nota de crédito, compens, indemniz, renunci, condon"
        ", deduc, descont, descuento"
    ),
)

_IT = Lexicon(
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
    unreadable_currency_words=_r("centesim[io] cents? franch[io]"),
    pound_words=(),
    weight_words=_w("peso pesa"),
    generic_currency=(r"dollar[oi]", r"franch[io]"),
    multiplier_words=_w("mila mille milione milioni miliardo miliardi"),
    percent_words=(r"punt[io]\s+percentual[ei]", r"per[\s-]?cento", r"percento"),
    amount_range_words=_w("a fino"),
    articles=_w("un una uno"),
    payment_prepositions=_w("in"),
    time_nouns=_w("giorno giorni settimana settimane mese mesi anno anni ora ore minuto minuti"),
    two_word_time_nouns={},
    count_nouns=_w(
        "scatola scatole cartone cartoni bancale bancali pezzo pezzi collo colli campione"
        " campioni ordine ordini bottiglia bottiglie articolo articoli"
    ),
    amount_nouns=_w(
        "importo importi prezzo prezzi costo costi spesa spese tariffa tariffe tasso tassi"
        " commissione commissioni onere oneri addebito addebiti valore valori credito crediti"
        " accredito accrediti rimborso rimborsi sconto sconti saldo saldi totale totali somma"
        " somme pagamento pagamenti"
    ),
    id_labels=_w("ordine fattura articolo versione numero codice"),
    months=_months(
        "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre"
        " novembre dicembre"
    ),
    month_abbreviations=_abbr("gen feb mar apr mag giu lug ago set|sett ott nov dic"),
    ambiguous_abbreviations=frozenset(),
    date_prepositions=_w(
        "il entro dal prima al tra fra da e"
    ),  # R1 (lead, 2026-12-22): words before both dates of a pair
    date_glue=frozenset(),
    day_suffixes=_w("o °"),
    date_range_words=_w("e al a"),
    period_words=_w("in fine entro"),
    part_words=_w("su di"),
    clock_words=(),
    weekdays=_w("lunedì martedì mercoledì giovedì venerdì sabato domenica"),
    date_joiners=_w("al a e"),
    date_labels=(
        r"data di consegna",
        r"data di arrivo",
        r"data di spedizione",
        r"scadenza",
        r"data",
        r"consegna",
        r"eta",
        r"etd",
    ),
    commitment_terms=_terms(
        "rimbors, accredit, credito, nota di credito, risarc, indennizz, compens, rinunc"
        ", abbuon, detra, dedurr, scont"
    ),
)

_NL = Lexicon(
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
    unreadable_currency_words=_r("cents? centen franks?"),
    pound_words=(r"pond(?:en)?",),
    weight_words=_w("gewicht gewogen weegt"),
    generic_currency=(r"dollars?", r"pond(?:en)?", r"franks?"),
    multiplier_words=_w("duizend miljoen miljoenen miljard miljarden"),
    percent_words=(r"procentpunt(?:en)?", r"procent"),
    amount_range_words=_w("tot"),
    articles=_w("een"),
    payment_prepositions=_w("in"),
    time_nouns=_w(
        "dag dagen werkdag werkdagen week weken maand maanden jaar jaren uur uren minuut minuten"
    ),
    two_word_time_nouns={},
    count_nouns=_w(
        "doos dozen stuk stuks monster monsters bestelling bestellingen pallet pallets karton"
        " kartons fles flessen artikel artikelen pakket pakketten"
    ),
    amount_nouns=_w(
        "bedrag bedragen prijs prijzen kost kosten uitgave uitgaven vergoeding vergoedingen"
        " tarief tarieven toeslag toeslagen waarde waarden krediet kredieten creditnota tegoed"
        " terugbetaling terugbetalingen restitutie korting kortingen totaal som sommen betaling"
        " betalingen saldo"
    ),
    id_labels=_w("artikel bestelling factuur nummer versie code"),
    months=_months(
        "januari februari maart april mei juni juli augustus september oktober november december"
    ),
    month_abbreviations=_abbr("jan feb mrt apr - jun jul aug sep|sept okt nov dec"),
    ambiguous_abbreviations=frozenset(),
    date_prepositions=_w(
        "op tot voor na tussen en uiterlijk vanaf"
    ),  # R1 (lead, 2026-12-22): words before both dates of a pair
    date_glue=frozenset(),
    day_suffixes=frozenset(),
    date_range_words=_w("en tot"),
    period_words=_w("in eind"),
    part_words=_w("van op"),
    clock_words=("uur",),
    weekdays=_w("maandag dinsdag woensdag donderdag vrijdag zaterdag zondag"),
    date_joiners=_w("en"),
    date_labels=(
        r"leverdatum",
        r"aankomstdatum",
        r"verzenddatum",
        r"vervaldatum",
        r"datum",
        r"levering",
        r"eta",
        r"etd",
    ),
    commitment_terms=_terms(
        "terugbetal, terugstort, vergoed, crediteer, creditnota, creditering, tegoed"
        ", compens, kwijtschel, afzien, aftrek, korting, in mindering"
    ),
)

_PT = Lexicon(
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
    unreadable_currency_words=_r("c[êe]ntimos? centavos? francos?"),
    pound_words=(r"libras?",),
    weight_words=_w("peso pesa pesam"),
    generic_currency=(r"d[óo]lar(?:es)?", r"libras?", r"francos?"),
    multiplier_words=_w("mil milhão milhao milhões milhoes milhar milhares bilhão bilhões"),
    percent_words=(r"pontos?\s+percentua(?:l|is)", r"por[\s-]cento"),
    amount_range_words=_w("a até"),
    articles=_w("um uma"),
    payment_prepositions=_w("em"),
    time_nouns=_w("dia dias semana semanas mês mes meses ano anos hora horas minuto minutos"),
    two_word_time_nouns={},
    count_nouns=_w(
        "caixa caixas palete paletes peça peças amostra amostras encomenda encomendas pedido"
        " pedidos garrafa garrafas artigo artigos unidade unidades"
    ),
    amount_nouns=_w(
        "montante montantes quantia quantias preço preços preco precos custo custos despesa"
        " despesas taxa taxas encargo encargos valor valores crédito créditos reembolso"
        " reembolsos devolução devoluções desconto descontos saldo saldos total totais soma"
        " somas pagamento pagamentos"
    ),
    id_labels=_w("encomenda pedido fatura artigo versão número numero código"),
    months=_months(
        "janeiro fevereiro março|marco abril maio junho julho agosto setembro outubro"
        " novembro dezembro"
    ),
    month_abbreviations=_abbr("jan fev mar abr mai jun jul ago set out nov dez"),
    ambiguous_abbreviations=frozenset(),
    date_prepositions=_w(
        "em até dia a de entre desde e"
    ),  # R1 (lead, 2026-12-22): words before both dates of a pair
    date_glue=_w("de do da"),
    day_suffixes=_w("o a °"),
    date_range_words=_w("e a até"),
    period_words=_w("em fim"),
    part_words=_w("de"),
    clock_words=("h",),
    weekdays=_w(
        "segunda terça quarta quinta sexta sábado domingo "
        "segunda-feira terça-feira quarta-feira quinta-feira sexta-feira"
    ),
    date_joiners=_w("a e"),
    date_labels=(
        r"data de entrega",
        r"data de chegada",
        r"data de envio",
        r"vencimento",
        r"data",
        r"entrega",
        r"eta",
        r"etd",
    ),
    commitment_terms=_terms(
        "reembols, crédito, nota de crédito, compens, indeniz, indemniz, ressarc, isent"
        ", isenç, abatimento, deduz, deduç, descont"
    ),
)

_LEXICONS: dict[str, Lexicon] = {lx.code: lx for lx in (_EN, _DE, _FR, _ES, _IT, _NL, _PT)}


@lru_cache(maxsize=len(LANGUAGES))
def lexicon(lang: str) -> Lexicon:
    """The lists of `lang`; `UnknownLanguage` for a language outside `LANGUAGES`."""
    if lang not in _LEXICONS:
        raise UnknownLanguage(f"no lexicon for language {lang!r}")
    return _LEXICONS[lang]


__all__ = [
    "LANGUAGES",
    "QUALIFIER",
    "UNKNOWN_LANGUAGE",
    "UNKNOWN_LANGUAGE_DETAIL",
    "Lexicon",
    "UnknownLanguage",
    "lexicon",
]
