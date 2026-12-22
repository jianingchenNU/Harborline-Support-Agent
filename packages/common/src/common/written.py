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

from common.number_words import JOINERS as _JOINERS_NW
from common.number_words import is_number_word as _is_number_word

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


# --- number words (en, de, fr, es, it, nl, pt): generated in `common.number_words` -------------
# a number word that is also an ordinary word: after a bare currency it counts only when it ends
# the clause (lead ruling on G2); in a money sentence it is not checked on its own
AMBIGUOUS_NUMBER_WORDS = frozenset(
    {"one", "once", "une", "un", "una", "uno", "eine", "ein", "een", "um", "uma", "due", "sei",
     "a", "an", "einen", "einem", "einer"}
)  # fmt: skip
JOINERS = _JOINERS_NW


def is_number_word(word: str) -> bool:
    """A generated cardinal word ("zweihundert", "five", "twenty-five")."""
    return _is_number_word(word)


# --- count and time nouns (M6 gate round 3, accounted kind (d)) -------------------------------
# a closed list without a second meaning: "set", "case", "unit", "business", "an", "m", "t", "g"
# and the like are not here (a number before them is no count)
TIME_NOUNS = frozenset(
    {
        "day", "days", "week", "weeks", "month", "months", "year", "years", "hour", "hours",
        "minute", "minutes",
        "tag", "tage", "tagen", "woche", "wochen", "monat", "monate", "monaten", "jahr", "jahre",
        "jahren", "stunde", "stunden", "werktag", "werktage", "werktagen", "arbeitstag",
        "arbeitstage", "arbeitstagen",
        "jour", "jours", "semaine", "semaines", "mois", "ans", "année", "années", "heure",
        "heures",
        "día", "días", "dia", "dias", "semana", "semanas", "mes", "meses", "año", "años", "hora",
        "horas",
        "giorno", "giorni", "settimana", "settimane", "mese", "mesi", "anno", "anni", "ore",
        "dag", "dagen", "werkdag", "werkdagen", "weken", "maand", "maanden", "jaar", "jaren",
        "uur", "uren",
        "mês", "ano", "anos",
    }
)  # fmt: skip
# two-word time nouns, one closed noun each (lead ruling (ii)): first word -> second words
TWO_WORD_TIME_NOUNS: dict[str, frozenset[str]] = {
    "business": frozenset({"day", "days"}),
    "working": frozenset({"day", "days"}),
    "calendar": frozenset({"day", "days"}),
}
COUNT_NOUNS = TIME_NOUNS | frozenset(
    {
        "carton", "cartons", "pallet", "pallets", "box", "boxes", "piece", "pieces", "pcs",
        "crate", "crates", "parcel", "parcels", "package", "packages", "container", "containers",
        "bag", "bags", "roll", "rolls", "drum", "drums", "bottle", "bottles", "item", "items",
        "order", "orders", "shipment", "shipments", "sample", "samples", "sku", "skus", "kg",
        "kgs", "lb", "lbs", "cbm", "teu", "feu", "tonne", "tonnes", "kilos", "kilo", "cm", "km",
        "karton", "kartons", "palette", "paletten", "stück", "stk", "kiste", "kisten", "paket",
        "pakete", "sendung", "sendungen", "muster",
        "colis", "palettes", "pièce", "pièces", "caisse", "caisses", "échantillon",
        "échantillons", "commande", "commandes",
        "caja", "cajas", "palé", "palés", "palet", "palets", "pieza", "piezas", "bulto",
        "bultos", "muestra", "muestras", "pedido", "pedidos",
        "scatola", "scatole", "cartone", "cartoni", "bancale", "bancali", "pezzo", "pezzi",
        "collo", "colli", "campione", "campioni", "ordini",
        "doos", "dozen", "stuk", "stuks", "monster", "monsters", "bestellingen",
        "caixa", "caixas", "palete", "paletes", "peça", "peças", "amostra", "amostras",
        "encomendas",
    }
)  # fmt: skip
UNIT_WORDS = COUNT_NOUNS  # round 2 name; a number before one counts that unit, not money
# singular count nouns: a number other than 1 before one is no count ("on the next 7 order"),
# lead ruling on count nouns 2; nouns whose plural equals the singular after a number (Stück,
# Karton, Muster, mois, colis, jaar, uur, the unit abbreviations) are not listed
SINGULAR_COUNT_NOUNS = frozenset(
    {
        "carton", "pallet", "box", "piece", "crate", "parcel", "package", "container", "bag",
        "roll", "drum", "bottle", "item", "order", "shipment", "sample", "tonne",
        "palette", "kiste", "paket", "sendung",
        "pièce", "caisse", "échantillon", "commande",
        "caja", "palé", "palet", "pieza", "bulto", "muestra", "pedido",
        "scatola", "cartone", "bancale", "pezzo", "collo", "campione",
        "doos", "stuk", "monster",
        "caixa", "palete", "peça", "amostra",
    }
)  # fmt: skip
# singular time nouns: after a number other than 1 only as an adjective before another word
# ("30 day term", "30-day term")
SINGULAR_TIME_NOUNS = frozenset(
    {
        "day", "week", "month", "year", "hour", "minute",
        "tag", "woche", "monat", "jahr", "stunde", "werktag", "arbeitstag",
        "jour", "semaine", "année", "heure",
        "día", "dia", "semana", "mes", "año", "hora",
        "giorno", "settimana", "mese", "anno",
        "dag", "werkdag", "maand",
        "mês", "ano",
    }
)  # fmt: skip
# amount nouns of the seven languages, singular and plural (lead, gate round 3): amount, price,
# cost, expense, fee, rate, tariff, charge, value, credit, refund, discount, balance, total, sum,
# payment. One shared list: such a noun makes a money sentence, and after a count or time noun it
# makes that noun part of an amount ("960 order credit", "960 day rate"). Left out on purpose:
# French "avoir" (also "to have") and German "Satz" (also "sentence").
AMOUNT_NOUNS = frozenset(
    {
        "amount", "amounts", "price", "prices", "cost", "costs", "expense", "expenses", "fee",
        "fees", "rate", "rates", "tariff", "tariffs", "charge", "charges", "value", "values",
        "worth", "credit", "credits", "refund", "refunds", "discount", "discounts", "rebate",
        "rebates", "balance", "balances", "total", "totals", "sum", "sums", "payment", "payments",
        "surcharge", "surcharges", "deposit", "deposits",
        "betrag", "beträge", "betraege", "preis", "preise", "kosten", "ausgabe", "ausgaben",
        "gebühr", "gebühren", "gebuehr", "gebuehren", "raten", "tarif", "tarife",
        "entgelt", "entgelte", "wert", "werte", "gutschrift", "gutschriften", "kredit", "kredite",
        "erstattung", "erstattungen", "rückerstattung", "rückerstattungen", "rabatt", "rabatte",
        "nachlass", "saldo", "salden", "summe", "summen", "gesamtbetrag", "gesamtpreis",
        "zahlung", "zahlungen", "aufpreis",
        "montant", "montants", "prix", "coût", "coûts", "cout", "couts", "dépense", "dépenses",
        "frais", "taux", "tarifs", "valeur", "valeurs", "crédit", "crédits",
        "remboursement", "remboursements", "remise", "remises", "rabais", "solde", "soldes",
        "totaux", "somme", "sommes", "paiement", "paiements", "versement", "versements",
        "importe", "importes", "monto", "montos", "precio", "precios", "coste", "costes", "costo",
        "costos", "gasto", "gastos", "tarifa", "tarifas", "tasa", "tasas", "cargo", "cargos",
        "valor", "valores", "crédito", "créditos", "reembolso", "reembolsos", "devolución",
        "devoluciones", "descuento", "descuentos", "saldos", "totales", "suma", "sumas", "pago",
        "pagos",
        "importo", "importi", "prezzo", "prezzi", "costi", "spesa", "spese", "tariffa",
        "tariffe", "tasso", "tassi", "commissione", "commissioni", "onere", "oneri", "addebito",
        "addebiti", "valore", "valori", "credito", "crediti", "accredito", "accrediti",
        "rimborso", "rimborsi", "sconto", "sconti", "saldi", "totale", "totali", "somma",
        "pagamento", "pagamenti",
        "bedrag", "bedragen", "prijs", "prijzen", "kost", "uitgave", "uitgaven", "vergoeding",
        "vergoedingen", "tarief", "tarieven", "toeslag", "toeslagen", "waarde", "waarden",
        "krediet", "kredieten", "creditnota", "tegoed", "terugbetaling", "terugbetalingen",
        "restitutie", "korting", "kortingen", "totaal", "som", "sommen", "betaling", "betalingen",
        "montante", "montantes", "quantia", "quantias", "preço", "preços", "preco", "precos",
        "custo", "custos", "despesa", "despesas", "taxa", "taxas", "encargo", "encargos",
        "devolução", "devoluções", "desconto", "descontos", "totais", "soma", "somas",
        "pagamentos",
    }
)  # fmt: skip
MONEY_AFTER_NOUN = AMOUNT_NOUNS
# plural amount words: a count noun only after a number WORD up to twelve ("these two amounts",
# lead ruling (v)+); a digit before them is no count
AMOUNT_PLURALS = frozenset(
    {
        "amounts", "prices", "fees", "charges", "balances", "totals", "sums", "costs", "payments",
        "beträge", "betraege", "preise", "gebühren", "gebuehren", "summen", "kosten", "zahlungen",
        "montants", "prix", "frais", "sommes", "coûts", "couts", "paiements",
        "importes", "precios", "cargos", "sumas", "costes", "costos", "pagos",
        "importi", "prezzi", "somme", "costi", "pagamenti", "spese",
        "bedragen", "prijzen", "betalingen",
        "valores", "preços", "precos", "taxas", "somas", "custos", "pagamentos",
    }
)  # fmt: skip
PAYMENT_PREPOSITIONS = frozenset({"in", "en", "em"})
# a number directly after one of these is an identifier (accounted kind (c)); a label may be
# followed by "#", ":", "." or its number in brackets ("version (7)")
ID_LABELS = frozenset(
    {
        "article", "art", "item", "sku", "po", "order", "invoice", "ticket", "claim", "no", "nr",
        "number", "ref", "reference", "code", "container", "version",
        "artikel", "bestellung", "rechnung", "auftrag", "nummer", "fassung", "lieferschein",
        "commande", "facture", "réf", "numéro", "numero",
        "pedido", "factura", "artículo", "articulo", "versión",
        "ordine", "fattura", "articolo", "versione",
        "bestelling", "factuur", "versie",
        "encomenda", "fatura", "artigo", "versão",
    }
)  # fmt: skip


__all__ = [
    "AMBIGUOUS_NUMBER_WORDS",
    "AMOUNT_NOUNS",
    "AMOUNT_PLURALS",
    "BRACKETS",
    "CLAUSE_ENDS",
    "COMMITMENT_TERMS",
    "COUNT_NOUNS",
    "ID_LABELS",
    "JOINERS",
    "MONEY_AFTER_NOUN",
    "PAYMENT_PREPOSITIONS",
    "SIGN_CURRENCIES",
    "SINGULAR_COUNT_NOUNS",
    "SINGULAR_TIME_NOUNS",
    "SPLIT",
    "TIME_NOUNS",
    "TWO_WORD_TIME_NOUNS",
    "UNIT_WORDS",
    "Seq",
    "Token",
    "is_boundary",
    "is_commitment_sentence",
    "is_number_word",
    "normalise",
    "tokens",
]


# --- commitment wording -------------------------------------------------------------------------
# Owner ruling on the M6.2b commitments check (2026-12-20): "an amount outside the authorised set
# that stands in the same sentence as commitment wording is `amount_mismatch`, whatever else it
# traces to. Commitment wording is a code lexicon, no model". A term matches case-insensitively at
# a word start ("rembours" matches "rembourser"); a term that starts with "%" matches only after a
# number ("2% off"), and a phrase matches with any blanks between its words. Known limit
# (recorded): a promise worded without any of these terms is not caught here; the Haiku check
# and, for money actions, the approver are the layers behind it.
COMMITMENT_TERMS: dict[str, tuple[str, ...]] = {
    "en": (
        "refund", "reimburse", "compensate", "compensation", "credit", "pay back",
        "pay you back", "paid back", "repay", "waive", "deduct", "discount", "% off",
        "off the price", "off the total", "off your order", "off your invoice", "write off",
    ),
    "de": (
        "erstatt", "rückerstatt", "rückzahl", "zurückzahl", "zurückerstatt", "gutschrift",
        "gutschreib", "vergüt", "entschädig", "kompensier", "erlass", "verzicht", "abzieh",
        "abzug", "rabatt", "nachlass", "preisnachlass",
    ),
    "fr": (
        "rembours", "crédit", "indemnis", "dédommag", "compens", "renonc", "dédui", "déduct",
        "rabais", "réduction",
    ),
    "es": (
        "reembols", "abon", "crédito", "nota de crédito", "compens", "indemniz", "renunci",
        "condon", "deduc", "descont", "descuento",
    ),
    "it": (
        "rimbors", "accredit", "credito", "nota di credito", "risarc", "indennizz", "compens",
        "rinunc", "abbuon", "detra", "dedurr", "scont",
    ),
    "nl": (
        "terugbetal", "terugstort", "vergoed", "crediteer", "creditnota", "creditering",
        "tegoed", "compens", "kwijtschel", "afzien", "aftrek", "korting", "in mindering",
    ),
    "pt": (
        "reembols", "crédito", "nota de crédito", "compens", "indeniz", "indemniz", "ressarc",
        "isent", "isenç", "abatimento", "deduz", "deduç", "descont",
    ),
}  # fmt: skip


def _term_pattern(term: str) -> str:
    words = r"\s+".join(re.escape(w) for w in term.split())
    if term.startswith("%"):
        return rf"\d\s?{words}(?!\w)"  # "2% off", "2 % off"; never "% offer"
    return rf"(?<!\w){words}"


_COMMITMENT = re.compile(
    "|".join(
        _term_pattern(term)
        for term in sorted(
            {t for terms in COMMITMENT_TERMS.values() for t in terms}, key=len, reverse=True
        )
    ),
    re.IGNORECASE,
)


def is_commitment_sentence(sentence: str) -> bool:
    """A term of the commitment lexicon (any of the seven languages) stands in `sentence`."""
    return _COMMITMENT.search(sentence) is not None
