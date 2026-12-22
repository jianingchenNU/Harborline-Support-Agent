"""Every number in a reply has one role and evidence of that role (M6 gate round 3, evidence
rule, second version; lead brief S1 to S6 and rulings T1b, T2 to T11, 2026-12-22).

S1, one decision point, default deny: every number of a text (digits, a number word, a range end,
a fraction word) gets exactly one role from its own form and position (`_role`, `_word_role`), and
`NumberEvidence.accepts` accepts it only against evidence of that role. No role is a finding; there
is no money-sentence switch. The roles: amount and percentage (the shared reader), date (a complete
date), day of the month ("am 15.", "Monday 15", "the 15th"), calendar week ("KW 15"), year (after
a year word), time of day, duration (a time unit by stem, "Kalendertagen", "dreijährige"), range
(both ends the role of the word after it; T2: an evidence range, or both ends single values),
goods quantity (a count noun or a noun of a product name; T6), identifier (letters, or digits
after an identifier label; T7: six or more digits equal to an evidence identifier need no label,
except directly after a commitment term or amount word in a commitment sentence), verbatim (the
number with a content word next to it as a trusted text writes it, "Net 30"), list marker (a
sequence 1, 2, 3 at line starts or after "Step"), fraction (half, "Fünftel", an ordinal before a
partitive or in the plural; T3). Digits before an unknown noun are a finding whose detail tells the
redraft how to write the quantity (T4); number words two to twelve before one stay unchecked.

S2, trust by origin: `NumberEvidence.add_facts` reads typed fields (money from `*_minor`, durations
and goods quantities from the field name, ISO dates); text from outside (the buyer's message and
reference, a PO number, notes, names) yields identifiers only, and the buyer's goods phrase
("order of 20 cartons") only for the same phrase in a sentence without a commitment term (T1b).
Product names yield nouns only. Numbers, durations and phrases from free text come only from KB
chunks and policy text (`add_text`). The evidence round-trips through JSON (`to_json` /
`from_json`) for `reply_drafts.evidence_snapshot`, bound to its message (S3).

S4: `untraced_numbers` never raises; a failure is one `check_failed` finding, so the reply is held.
S5: web addresses (any "label.label" with a letter-only last part, "//host", link targets, the
defanged forms) must be in the evidence or be our own host. S6: every step is linear.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from functools import lru_cache
from typing import Any, cast

from common.money_text import is_currency_word, read_text
from common.number_words import number_word_value, ordinal_value
from common.written import (
    AMBIGUOUS_NUMBER_WORDS,
    AMOUNT_NOUNS,
    COUNT_NOUNS,
    TIME_NOUNS,
    Token,
    is_commitment_sentence,
    normalise,
    tokens,
)
from common.written_dates import is_month_word, read_dates, sentence_spans

UNTRACED_NUMBER = "untraced_number"
CLAIM_LINE = "claim_line"  # U10: the fact kind of a claim-line quantity (`draft_reply`)
_VERSION = 3  # U2/U5: buyer identifiers, goods units and measures
_MAX_DIGITS = 18


def _words(text: str) -> list[str]:
    return text.split()


# --- closed classes ------------------------------------------------------------------------------
_FUNCTION_WORDS = frozenset(
    _words(
        """about above across after against along among around as at before behind below beside
    between beyond but by despite down during except for from in inside into like near of off on
    onto out over past per since than through till to toward towards under until up upon via with
    within without and or nor so yet if because although though while unless whether once when
    where then also either neither both i me my mine the a an this that these those each every
    some any no all
    another other such what which who we us our ours you your yours he him his she her it its they
    them their will shall would should can could may might must have has had be been being is are
    was were do does did not
    ab an auf aus bei bis durch für gegen hinter innerhalb mit nach neben ohne seit über um unter
    von vor während wegen zu zwischen binnen pro und oder aber sondern denn doch als wie wenn weil
    dass ob der die das den dem des ein eine einen einem einer eines kein keine diese dieses jede
    jeden alle wir uns unser unsere ihr ihre ihnen sie es sich werden wird wurde haben hat sind ist
    war kann können muss soll sollte nicht zum zur im am ins beim vom
    à après avant avec chez contre dans de depuis dès devant durant en entre par parmi pendant pour
    sans selon sous sur vers et ou mais donc ni car que qu quand si comme le la les l un une des du
    au aux ce cet cette ces chaque tout tous toutes nous notre nos vous votre vos il elle ils elles
    leur leurs se son sa ses on y est sont sera été avoir ai a avons avez ont va peut doit ne pas
    ante bajo con desde hacia hasta para por según sin sobre tras e o u pero sino porque aunque
    cuando el los las lo una unos unas al del este esta estos estas ese esa cada todo toda todos
    todas nos nuestro nuestra usted ustedes él ellos ellas le les su sus ser es son será estar está
    haber he ha han hemos puede pueden debe no
    ad allo alla ai agli alle da dal dallo dalla dai dagli dalle di dello della dei degli delle nel
    nello nella nei negli nelle su sul sulla sui per tra fra entro oltre senza verso dopo prima ed
    od ma perché che né il gli uno questo questa questi queste ogni tutti tutte noi ci nostro
    nostra voi lui lei loro suo sua è sono sarà stato avere ho ha abbiamo hanno può possono deve
    non
    aan achter binnen bij boven buiten door langs met na naar naast om onder op over sinds te tegen
    tot tussen uit van voor zonder en maar want dus dat omdat de het een deze dit die elk elke alle
    geen wij we ons onze u uw hij zijn zij ze haar hun zich is was wordt worden zal zullen kan
    kunnen moet niet
    ao aos às do da dos das no na nos nas pelo pela num numa porém nem embora enquanto pois os as
    um uns umas cada nós nosso nossa você vocês ele ela eles elas lhe lhes seu sua seus suas é são
    será ter tem temos têm vai pode podem deve devem não"""
    )
)
_YEAR_WORDS = frozenset(
    _words(
        "in im en nel em since until year seit jahr depuis année desde año dal anno sinds jaar ano "
        "fiscal fy dans"
    )
)
_DAY_WORDS = frozenset(_words("am den le il op día dia giorno"))  # "am 15.", "el día 15"
_THE_DAY = frozenset(_words("on by until till from before after"))  # "by the 15"
_WEEKDAYS = frozenset(
    _words("""monday tuesday wednesday thursday friday saturday sunday montag dienstag mittwoch
    donnerstag freitag samstag sonntag lundi mardi mercredi jeudi vendredi samedi dimanche lunes
    martes miércoles jueves viernes sábado domingo lunedì martedì mercoledì giovedì venerdì sabato
    domenica maandag dinsdag woensdag donderdag vrijdag zaterdag zondag segunda terça quarta
    quinta sexta""")
)
_WEEK_LABELS = frozenset(_words("week kw cw woche kalenderwoche semaine semana settimana"))
_STEP_LABELS = frozenset(_words("step schritt étape etape paso passo stap"))
_DASHES = "-\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
# the identifier labels that name one kind of field: digits after them need that kind
# U2: every identifier label names one kind; there is no unclassed label
_LABEL_CLASS = {
    **dict.fromkeys(
        _words("sku article artikel art item articolo artículo articulo artigo"), "sku"
    ),
    **dict.fromkeys(_words("version fassung versión versione versie versão"), "version"),
    **dict.fromkeys(_words("doc document dokument documento lieferschein"), "document"),
    **dict.fromkeys(
        _words("order po so bestellung auftrag commande pedido ordine bestelling encomenda"),
        "order",
    ),
    **dict.fromkeys(_words("invoice rechnung facture factura fattura factuur fatura"), "invoice"),
    **dict.fromkeys(_words("claim reklamation réclamation reclamación reclamo"), "claim"),
    **dict.fromkeys(_words("container"), "container"),
    **dict.fromkeys(_words("ticket"), "ticket"),
}
_CLASSES = frozenset(_LABEL_CLASS.values())
ANY_KIND = "any"  # a generic label opening a sentence: an identifier the run trusts, any kind
# U2/U3: a reference format names its kind
_REF_KINDS = (
    (re.compile(r"(?:so|po)-?\d[\w/-]*"), "order"),
    (re.compile(r"inv-?\d[\w/-]*"), "invoice"),
    (re.compile(r"clm-?\d[\w/-]*"), "claim"),
    (re.compile(r"[a-z]{4}\d{7}"), "container"),
)
# a generic label ("no.", "Nr.", "n°", "number") takes the kind of the label directly before it
_COPULA = frozenset(_words("is ist est es è é"))
_DOC_INVOICE = frozenset(_words("commercial proforma pro-forma forma handelsrechnung commerciale"))
_GENERIC_LABELS = frozenset(_words("no nr n number nummer numéro numero ref reference réf id code"))
_FIELD_CLASS = {
    **dict.fromkeys(("sku", "default_code", "product_code", "article", "item_code"), "sku"),
    **dict.fromkeys(("version", "order_version"), "version"),
    **dict.fromkeys(("doc_id", "document_id", "document"), "document"),
    **dict.fromkeys(("so_no", "po_no", "order", "order_no", "order_ref"), "order"),
    **dict.fromkeys(("number", "invoice", "invoice_no", "invoice_number"), "invoice"),
    **dict.fromkeys(("claim_id",), "claim"),
    **dict.fromkeys(("container_nos", "container_no", "container"), "container"),
    **dict.fromkeys(("ticket_ref",), "ticket"),
}


def _field_class(key: str) -> str | None:
    return _FIELD_CLASS.get(key)


# U3: digits with unit-like letters are no identifier
_GLUED_UNIT = re.compile(
    r"(\d{1,18})(h|hr|hrs|d|w|k|x|pcs|kg|kgs|g|t|cm|mm|m|km|m2|m3|cbm|l|lb|lbs|ft|%)"
)
_PREFIX_UNIT = re.compile(r"(kw|cw|w|q)(\d{1,2})")
_GLUED_CODE = re.compile(r"(\d{1,18})([a-z]{3})|([a-z]{3})(\d{1,18})")
# a reference format of the system: a buyer token shorter than five characters needs one
_REF_FORMAT = re.compile(r"(?:so|inv|clm|po)-?\d[\w/-]*|[a-z]{4}\d{7}|b/l[\w-]*")
_DOC_FILE = re.compile(r"(.+)\.(pdf|docx?|xlsx?|csv|jpe?g|png|tiff?|zip|txt)")
# U5: measures, each by its own unit
_MEASURE = {
    **dict.fromkeys(
        _words("kg kgs kilo kilos kilogram kilograms kilogramm kilogramme kilogrammes"), "kg"
    ),
    **dict.fromkeys(_words("g gram grams gramm gramme grammes"), "g"),
    **dict.fromkeys(_words("t tonne tonnes ton tons"), "t"),
    **dict.fromkeys(_words("cm"), "cm"),
    **dict.fromkeys(_words("mm"), "mm"),
    **dict.fromkeys(_words("m metre metres meter meters"), "m"),
    **dict.fromkeys(_words("km"), "km"),
    **dict.fromkeys(_words("m2 sqm"), "m2"),
    **dict.fromkeys(_words("m3 cbm"), "m3"),
    **dict.fromkeys(_words("l litre litres liter liters"), "l"),
    **dict.fromkeys(_words("inch inches"), "inch"),
    **dict.fromkeys(_words("ft feet foot"), "ft"),
    **dict.fromkeys(_words("lb lbs"), "lb"),  # "pounds" is a weight only beside "weighs"
}
_MEASURE_FIELD = re.compile(r"_(kg|g|t|cm|mm|m|km|m2|m3|cbm|l|lb)$")
# U5: goods units that differ from pieces when the evidence names them
_UNIT_CLASS = {
    **dict.fromkeys(
        _words("pallet pallets palette paletten palettes palé palés palet palets bancale bancali"),
        "pallet",
    ),
    **dict.fromkeys(_words("container containers teu feu"), "container"),
    **dict.fromkeys(
        _words(
            "carton cartons karton kartons cartone cartoni box boxes kiste kisten caja cajas"
            " caisse caisses scatola scatole crate crates caixa caixas doos kist kisten krat"
            " kratten"
        ),
        "carton",
    ),
    **dict.fromkeys(
        _words("document documents dokument dokumente documento documentos documenti documenten"),
        "document",
    ),
}
_DOC_NOUNS = frozenset(w for w, c in _UNIT_CLASS.items() if c == "document")
_PER = frozenset(_words("per pro par por je"))
# U7: business days are their own unit
_BUSINESS = re.compile(
    r"business|working|work|werk|arbeit|bank|ouvr[ée]|ouvrable|h[áa]bil|laborable|lavorativ|"
    r"[úu]til|[úu]teis",
    re.IGNORECASE,
)
_DISCOUNT = re.compile(r"discounts?|rabatt\w*|remises?|descuentos?|scont[oi]|kortings?|descontos?")
_SKU_HEADERS = frozenset(_words("sku article artikel articolo artículo articulo"))


def _labelled(s: str) -> list[str]:
    """The identifiers after a label in a trusted text, as "kind:value" and the bare value."""
    if not any(c.isdigit() for c in s):
        return []
    norm = normalise(s)
    toks = [t for t in tokens(norm) if t.kind != "sp"]
    out: list[str] = []
    for a, b in _chains_of(toks):
        part = toks[a : b + 1]
        if not any(t.kind == "num" for t in part):
            continue
        cls, _ = _label_at(toks, a)
        value = norm[part[0].start : part[-1].end].lower()
        if cls is not None and len(value) <= 64 and not _unit_like(value):
            out += [f"{cls}:{value}", value]
    return out


def _unit_class(word: str) -> str:
    return _UNIT_CLASS.get(word.lower(), "piece")


def _w(toks: Sequence[Token], k: int) -> str:
    return toks[k].text.lower() if 0 <= k < len(toks) and toks[k].kind == "word" else ""


def _label_at(toks: Sequence[Token], a: int) -> tuple[str | None, bool]:
    """U2: the kind of the identifier label directly before token a, and whether a colon stands
    between ("Order: 5"). Only "#", "°" and the dot of "no." / "Nr." may stand between; a full
    stop or a bracket ends the label."""
    q, colon = a - 1, False
    if q >= 0 and toks[q].kind != "word":
        mark = toks[q].text
        if mark in ("#", "°", "º"):
            q -= 1
        elif mark == ":":
            colon, q = True, q - 1
        elif mark == "." and _w(toks, q - 1) in ("no", "nr", "n"):
            q -= 1
        else:
            return None, False
    word = _w(toks, q)
    if not colon and word in _COPULA and _w(toks, q - 1) in _GENERIC_LABELS:
        q -= 1  # "Your order number is 7": the copula after a generic label
        word = _w(toks, q)
    if word in _GENERIC_LABELS:
        q -= 1
        if q >= 0 and toks[q].text == "#":
            q -= 1
        if q < 0 or toks[q].kind == "nl" or toks[q].text in ".!?":
            return ANY_KIND, colon  # "Nr. 4471" opening a sentence: a trusted identifier
        word = _w(toks, q)
    cls = _LABEL_CLASS.get(word)
    if cls == "invoice" and _w(toks, q - 1) in _DOC_INVOICE:
        return "document", colon  # "commercial invoice 318": a document of the order
    return cls, colon


def _chains_of(toks: Sequence[Token]) -> Iterable[tuple[int, int]]:
    """Token ranges [a, b] glued with no blank (words, numbers, and - / # _ . : between them);
    trailing marks belong to no chain. Linear."""

    def link(t: Token) -> bool:
        return t.kind in ("word", "num") or (t.kind == "p" and t.text in "-/#_.:\u2013")

    a, n = 0, len(toks)
    while a < n:
        b = a
        while (
            b + 1 < n and toks[b + 1].start == toks[b].end and link(toks[b]) and link(toks[b + 1])
        ):
            b += 1
        nxt = b + 1
        while b > a and toks[b].kind == "p":
            b -= 1
        yield a, b
        a = nxt


def _unit_like(value: str) -> bool:
    """U3: "24h", "KW3", "5k", "500EUR": a unit, a week, a multiple or a currency, no identifier."""
    if _GLUED_UNIT.fullmatch(value) or _PREFIX_UNIT.fullmatch(value):
        return True
    m = _GLUED_CODE.fullmatch(value)
    return m is not None and _currency_code((m[2] or m[3]).upper()) is not None


def _buyer_token(value: str) -> bool:
    """U3: a buyer's token is an identifier with five characters or more, letters and digits,
    or in a reference format of the system; never a unit-like token."""
    if _unit_like(value) or re.fullmatch(r"\d+[^\W\d_]+", value):
        return False  # "500net": a number with a word glued to it, no reference
    if _REF_FORMAT.fullmatch(value):
        return True
    return (
        len(value) >= 5
        and re.search(r"\d", value) is not None
        and re.search(r"[^\W\d_]", value) is not None
    )


_RANGE = frozenset(
    _words(
        "- \u2010 \u2011 \u2012 \u2015 \u2212 \u2013 \u2014 to bis à a al tot até au and und et y e"
        " en or oder ou o"
    )
)
_COUNT = (COUNT_NOUNS - TIME_NOUNS) | {"units", "sets"}
_ORDINAL_SUFFIX = re.compile(r"\d{1,2}(?:st|nd|rd|th|e|er|ème|eme|º|ª|°)", re.IGNORECASE)
_TIME = re.compile(r"\d{1,2}:\d{2}")
# time units by stem: the head of a compound is its end (Kalendertagen, workdays, dreijährige)
_UNIT_END = [
    ("fortnight", r"fortnights?|quinzaines?|quincenas?|quindicin[ae]|quinzenas?"),
    ("weekend", r"weekends?|weekeinden?|wochenenden?"),  # T10
    ("day", r"days?|tag(?:e|en|es|s)?|tägig\w*|dagen|daags\w*|journées?|giorn[oi]|giornat[ae]"),
    ("week", r"weeks?|wochen?|wöchig\w*|weken|semaines?|semanas?|settiman[ae]"),
    ("month", r"months?|monat(?:e|en|s)?|monatig\w*|maand(?:en)?"),
    ("year", r"years?|jahr(?:e|en|es)?|jährig\w*|jaren|jarig\w*|années?"),
    ("quarter", r"quarters?|quartal(?:e|en|s)?|kwarta(?:a)?l(?:en)?|trimestr(?:es?|i)"),
    ("hour", r"hours?|stunden?|stündig\w*|heures?"),
    ("night", r"nights?|nacht|nächten?|nuits?|noches?|nott[ei]|noites?"),
    ("minute", r"minutes?|minuten"),
]
_UNIT_RE = [(u, re.compile(rf"(?:{p})$")) for u, p in _UNIT_END]
_UNIT_WORD = {
    **dict.fromkeys(_words("dag dia día dias días jour jours"), "day"),
    **dict.fromkeys(_words("week wk wks"), "week"),
    **dict.fromkeys(_words("mois mes meses mese mesi mês"), "month"),
    **dict.fromkeys(_words("an ans año años anno anni ano anos jaar yr yrs"), "year"),
    **dict.fromkeys(_words("hr hrs uur uren hora horas ora ore"), "hour"),
    # K2: decades and semesters are time units of their own
    **dict.fromkeys(
        _words(
            "decade decades jahrzehnt jahrzehnte jahrzehnten jahrzehnts dekade dekaden décennie "
            "décennies década décadas decennio decenni decennium decennia"
        ),
        "decade",
    ),
    **dict.fromkeys(
        _words("semester semesters semestre semestres semestri sem sems"),
        "semester",
    ),
}
_FRACTION = re.compile(
    r"half|halves|hälfte|halb\w*|drittel|viertel|moitié|tiers|quart|mitad|medio|"
    r"media|tercio|metà|mezzo|helft|halve|derde|kwart|metade|meio|terço|double|twice|triple|"
    r"thrice|doppelt\w*|dreifach\w*|doble|doppio|triplo|dubbel\w*|dobro|dutzend|douzaine|"
    r"docena|dozzina|dozijn|dúzia",
)
_NUMBER_SHAPED = re.compile(  # only next to a currency word: a number word no reader reads
    r"(?:tausend|hundert|zehn|zig|ßig|mille|mila|cento|cents|cent|cientos|ciento|cien|mil|duizend"
    r"|honderd|tien|tig|hundred|thousand|teen|ty)$|^(?:zwei|drei|vier|fünf|sechs|sieben|acht|neun"
    r"|zehn|elf|zwölf|dieci|venti|trenta|vijf|zes|zeven|negen|twaalf|elf)\w{3,}"
)
# after an ordinal, the words that make it a fraction ("a tenth of", "la tercera parte del")
_PARTITIVE = frozenset(_words("of des der du de del dello della dell van do da dos das"))
_GOODS_COMMITMENT = re.compile(  # ruling c: a promise about goods is a commitment too
    r"(?<![^\W\d_])(?:replac\w*|resend\w*|re-?ship\w*|ersetz\w*|ersatz\w*|nachliefer\w*|"
    r"rempla[cç]\w*|réexpédi\w*|reemplaz\w*|reenví\w*|reenvi\w*|sostitu\w*|rispedi\w*|"
    r"vervang\w*|substitu\w*|reenvia\w*)",
    re.IGNORECASE,
)
_PERCENT_STEM = re.compile(r"prozent|percent|pourcent|porcent|procent", re.IGNORECASE)
_ARTICLES = frozenset(
    _words("the der die das den dem des le la les l el los las il lo gli i de het o a os as")
)
_LATIN_PREFIX = {"bi": 2, "tri": 3, "quadri": 4, "cuatri": 4, "quinqu": 5, "quinqui": 5}
_LATIN_YEARS = re.compile(
    r"(bi|tri|quadri|cuatri|quinqui?)en+(?:al|ale|ali|ales|ial|io|nio|nal|el)s?"
)
_DOZEN = frozenset(_words("dozen dozens dutzend douzaine docena dozzina dúzia"))
_PERCENT_PHRASES = frozenset(
    {("pour", "cent"), ("por", "ciento"), ("per", "cento"), ("por", "cento")}
)
_GROUPED = re.compile(r"\d{1,3}(?:[,.\u00a0 ]\d{3})+")
_TABLE_GOODS = re.compile(
    r"qty|quantit\w*|menge|anzahl|pcs|pieces|units|count|cantidad|quantità|stück|stk"
)
_DOC_EXT = frozenset(_words("pdf docx xlsx csv jpg png"))
_ADDR = re.compile(
    r"(?:(?<![a-z0-9+.-])[a-z][a-z0-9+.-]{0,30}:)?//[^\s<>\"'()\[\]]+"
    r"|\bftp:[^\s<>\"']*"
    r"|(?<![\w@.%+-])[\w-]+(?:\.[\w-]+)*\.(?P<tld>[^\W\d_]{2,})(?![\w@-])(?::\d+)?"
    r"(?:[/?#][^\s<>\"'()\[\]]*)?",
    re.IGNORECASE,
)
_TARGET = re.compile(r"\]\(\s*([^)\s]+)|href\s*=\s*[\"']?([^\"'\s>]+)", re.IGNORECASE)
_DEFANG = re.compile(
    r"\[\.\]|\(\.\)|\[dot\]|\(dot\)|%2e|[\u3002\uff0e\u2024\ufe52]"
    r"|(?<=[a-z0-9]),(?=(?:com|net|org|info|biz|io|de|uk|eu|fr|nl|pt|cn|ch|pl|se|dk|fi"
    r"|example)\b)",  # S5: "harborline,com"
    re.IGNORECASE,
)
_ISO_DT = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}:\d{2}))?")
_OUTSIDE = frozenset(
    _words(
        "reference po_no client_order_ref note notes name consignee company contact contact_name "
        "partner_name email subject street city address customer_note"
    )
)
_OUTSIDE_ENDS = ("_name", "_note", "_notes", "_ref", "_reference", "_email", "_address")


def _outside(key: str) -> bool:
    """A field whose text the buyer or a person typed: identifiers only, never a value."""
    return key in _OUTSIDE or (key.endswith(_OUTSIDE_ENDS) and key not in _PRODUCT)


_PRODUCT = frozenset(_words("desc description product product_name name title"))
_PHRASE_FIELDS = frozenset(_words("payment_terms statement basis"))
_INT_GOODS = re.compile(
    r"(?<!new_)qty|quantit|packages|pieces|cartons|units|pallets|count|missing|damaged|moq|"
    r"min_order"
)
_INT_IDENT = re.compile(r"(?:^|_)(?:id|no|nr|number|ref|version|sku|code)$")
_PCT_FIELD = re.compile(r"percent|pct|_rate$")
_SETS = (
    "proposal_goods",
    "text_goods",
    "measures",
    "buyer_idents",
    "money",
    "percentages",
    "dates",
    "times",
    "durations",
    "ranges",
    "goods",
    "idents",
    "buyer_goods",
    "digit_ids",
    "nouns",
    "products",
    "phrases",
    "addresses",
)


def time_unit(word: str) -> str | None:
    w = word.lower()
    if (
        w in _WEEKDAYS
        or w in ("today", "holiday", "holidays", "birthday", "heute")
        or w.endswith(
            ("percentage", "percentages", "advantage", "advantages", "vintage", "stage", "stages")
        )
    ):
        return None  # English words that end like a German "-tage"
    if w in _UNIT_WORD:
        return _UNIT_WORD[w]
    for unit, rx in _UNIT_RE:
        if rx.search(w):
            return unit
    return None


def _stems(word: str) -> set[str]:
    """The word and each of its forms without a plural or case ending (K1: "glasses" and
    "glass" share "glass")."""
    w = word.lower()
    out = {w}
    for end in ("es", "s", "en", "n", "e"):
        if w.endswith(end) and len(w) - len(end) >= 3:
            out.add(w[: -len(end)])
    return out


def _pct(p: Decimal) -> str:
    return format(p.normalize(), "f")


def _address(link: str) -> str:
    low = _DEFANG.sub(".", link.lower()).rstrip(".,;:!?)")
    low = re.sub(r"^[a-z][a-z0-9+.-]*:(?://)?|^//", "", low).removeprefix("www.")
    return low.rstrip("/")


def _host(addr: str) -> str:
    return re.split(r"[/?#:]", addr, maxsplit=1)[0]


# --- the words of a text -------------------------------------------------------------------------
@dataclass(frozen=True)
class _Num:
    """One number of a text with its role: `role` names it, `value` what it is compared by."""

    role: str  # amount percentage date day week year time duration range goods identifier
    # list verbatim fraction number unknown_noun unchecked (words 2-12) long_identifier
    value: Any
    text: str
    key: tuple[object, ...] = ()
    at: int = -1  # the offset whose sentence decides a commitment (goods, long identifiers)
    phrase: str = ""  # T1b: "order of 20 cartons", the goods phrase a buyer's quantity needs


class _Text:
    """A normalised text, its tokens (no blanks) and what the readers read in it."""

    def __init__(self, text: str) -> None:
        self.norm = norm = _DEFANG.sub(".", normalise(text))
        self.toks = [t for t in tokens(norm) if t.kind != "sp"]
        self.reading = read_text(text)
        self.dates = read_dates(norm)
        spans = sorted(
            [
                *self.reading.read_spans,
                *self.reading.reported_spans,
                *((s, e) for s, e, _ in self.dates),
            ]
        )
        self.starts = [s for s, _ in spans]
        self.ends: list[int] = []
        top = -1
        for _, e in spans:
            top = max(top, e)
            self.ends.append(top)
        self.run = self._runs()  # per token: the run of numbers ("+49 40 1234567") it is in
        self.consumed: set[int] = set()  # the further ends of a range read with its first end
        self.sentences = sentence_spans(norm)
        self._committed: dict[int, bool] = {}
        self._money: dict[int, bool] = {}
        self.line_start = self._line_starts()
        self.markers = self._markers()
        self.cells = self._table_columns()

    def commitment(self, at: int) -> bool:
        """Whether the sentence at offset `at` has a commitment term."""
        k = bisect_right(self.sentences, (at, 1 << 62)) - 1
        if k not in self._committed:
            a, b = self.sentences[k] if k >= 0 else (0, len(self.norm))
            sentence = self.norm[a:b]
            self._committed[k] = is_commitment_sentence(sentence) or bool(
                _GOODS_COMMITMENT.search(sentence)
            )
        return self._committed[k]

    def money_sentence(self, at: int) -> bool:
        """Whether the sentence at offset `at` has an amount noun ("total", "refund")."""
        k = bisect_right(self.sentences, (at, 1 << 62)) - 1
        if k not in self._money:
            a, b = self.sentences[k] if k >= 0 else (0, len(self.norm))
            words = re.findall(r"[^\W\d_]+", self.norm[a:b].lower())
            self._money[k] = any(w in AMOUNT_NOUNS for w in words)
        return self._money[k]

    def covered(self, t: Token) -> bool:
        k = bisect_right(self.starts, t.start) - 1
        return k >= 0 and self.ends[k] >= t.end

    def word(self, k: int) -> str:
        toks = self.toks
        return toks[k].text.lower() if 0 <= k < len(toks) and toks[k].kind == "word" else ""

    def glued(self, k: int) -> bool:
        return 0 < k < len(self.toks) and self.toks[k].start == self.toks[k - 1].end

    def _runs(self) -> list[tuple[int, int]]:
        toks, out, a = self.toks, [(k, k) for k in range(len(self.toks))], None
        for k in range(len(toks) + 1):
            inside = k < len(toks) and (toks[k].kind == "num" or toks[k].text in ("+", "(", "/"))
            if inside and a is None:
                a = k
            elif not inside and a is not None:
                for q in range(a, k):
                    out[q] = (a, k - 1)
                a = None
        return out

    def _line_starts(self) -> set[int]:
        out: set[int] = set()
        first = True
        for k, t in enumerate(self.toks):
            if t.kind == "nl":
                first = True
            elif first and t.kind == "p" and t.text in "-*#>":
                continue
            elif first:
                out.add(k)
                first = False
        return out

    def _markers(self) -> frozenset[int]:
        """U4: the token indexes of list markers: a number at a line start with "." or ")"
        directly after it (or after a step word), in the sequence 1, 2, ... n (a new list starts
        at 1; a lone "1." is one item)."""
        out: set[int] = set()
        expected = 1
        for k, t in enumerate(self.toks):
            if t.kind != "num" or not t.text.isdigit() or len(t.text) > 3:
                continue
            nxt = self.toks[k + 1] if k + 1 < len(self.toks) else None
            dotted = (
                k in self.line_start
                and nxt is not None
                and nxt.text in (".", ")")
                and nxt.start == t.end
            )
            if not (dotted or self.word(k - 1) in _STEP_LABELS):
                continue
            v = int(t.text)
            if v in (expected, 1):
                out.add(k)
                expected = v + 1
        return frozenset(out)

    def _table_columns(self) -> dict[int, str]:
        """Token index -> header cell text, for the tokens in the cells of a table row."""
        out: dict[int, str] = {}
        header: list[str] | None = None
        cell = 0
        line: list[int] = []
        for k in range(len(self.toks) + 1):
            if k < len(self.toks) and self.toks[k].kind != "nl":
                line.append(k)
                continue
            bars = [q for q in line if self.toks[q].text == "|"]
            if not bars:
                header = None
            else:
                texts: list[list[int]] = [[]]
                for q in line:
                    if self.toks[q].text == "|":
                        texts.append([])
                    else:
                        texts[-1].append(q)
                if line and self.toks[line[0]].text == "|":
                    texts = texts[1:]
                if header is None:
                    header = [" ".join(self.toks[q].text.lower() for q in c) for c in texts]
                else:
                    for cell, qs in enumerate(texts):
                        for q in qs:
                            out[q] = header[cell] if cell < len(header) else ""
            line = []
        return out


def _value_word(txt: _Text, k: int) -> tuple[int | None, int]:
    """The value of a number word at token k ("twenty-five" over three tokens) and its last
    token."""
    w = txt.word(k)
    if not w:
        return None, k
    best, last, q, joined = number_word_value(w), k, k, w
    while (  # "twenty-five", "quatre-vingt-dix": the longest hyphen chain with a value
        q + 2 < len(txt.toks)
        and q - k < 6
        and txt.toks[q + 1].text == "-"
        and txt.glued(q + 1)
        and txt.glued(q + 2)
        and txt.word(q + 2)
    ):
        joined = f"{joined}-{txt.word(q + 2)}"
        q += 2
        v = number_word_value(joined)
        if v is not None:
            best, last = v, q
    return best, last


def _after(
    txt: _Text, k: int, nouns: set[str], inner: bool = False
) -> tuple[str, str, list[int], bool]:
    """What the number ending at token k counts: ("measure", unit), ("duration", unit),
    ("goods", noun), ("unknown", noun) or ("none", ""), the token indexes of the further range
    ends ("5 to 10 days", "two or seven days"), and whether the unit or noun stands directly
    after the number (U1)."""
    toks, j = txt.toks, k + 1
    ends: list[int] = []
    while j + 1 < len(toks) and len(ends) < 3 and toks[j].text.lower() in _RANGE:
        nxt = toks[j + 1]
        if nxt.kind == "num" and nxt.text.isdigit() and len(nxt.text) <= _MAX_DIGITS:
            ends.append(j + 1)
            j += 2
        elif _value_word(txt, j + 1)[0] is not None:
            ends.append(j + 1)
            j = _value_word(txt, j + 1)[1] + 1
        else:
            break
    if j < len(toks) and toks[j].text == "-" and txt.glued(j):
        j += 1  # "three-year"
    if txt.word(j) == "out" and txt.word(j + 1) == "of":
        j += 1  # "12 out of 15 cartons"
    # B2: "3 of the 12 cartons" counts cartons
    if not ends and not inner and txt.word(j) in _PARTITIVE:
        q = j + 1
        while q < j + 3 and txt.word(q) in _ARTICLES:
            q += 1
        if q < len(toks) and toks[q].kind == "num" and toks[q].text.isdigit():
            kind, unit, _, _ = _after(txt, q, nouns, inner=True)
            return kind, unit, [], False
        inner_value, last = _value_word(txt, q)
        if inner_value is not None:
            kind, unit, _, _ = _after(txt, last, nouns, inner=True)
            return kind, unit, [], False
    first_word = txt.word(j)
    if first_word in _MEASURE:  # U5: "120 kg" is a measure, never goods
        return "measure", _MEASURE[first_word], ends, True
    if (
        first_word in _PER
        and _goods_noun(txt.word(j + 1), nouns)
        and not txt.money_sentence(toks[k].start)  # "a price of 120 per table" is money
    ):
        return "goods", "piece", ends, True  # "packed 48 per carton": pieces per carton
    words: list[str] = []
    while len(words) < 4:  # K1: two describing words, then a two-word unit ("full working days")
        w = txt.word(j + len(words))
        if not w or w in _FUNCTION_WORDS or (w not in _COUNT and number_word_value(w) is not None):
            break
        words.append(w)
    head = next((q for q, w in enumerate(words) if time_unit(w) is not None), None)
    if head is not None and head > 2 and not _BUSINESS.match(words[head - 1]):
        head = None  # K1: at most two describing words
    kind = "duration"
    if head is None:
        head = next((q for q, w in enumerate(words[:3]) if _goods_noun(w, nouns)), None)
        kind = "goods"
    if head is not None and (head + 1 >= len(words) or words[head + 1] not in AMOUNT_NOUNS):
        w = words[head]
        if kind == "goods":
            return kind, w, ends, head == 0
        unit = time_unit(w) or ""
        around = [*words[: head + 1], txt.word(j + head + 1)]  # "jours ouvrés", "Werktagen"
        if any(_BUSINESS.match(x) for x in around if x):
            unit = f"business_{unit}"  # U7
        return kind, unit, ends, head == 0
    first = words[0] if words else ""
    return ("unknown", first, ends, True) if first else ("none", "", ends, False)


def _goods_noun(w: str, nouns: set[str]) -> bool:
    return (
        bool(w)
        and (w in _COUNT or w in _DOC_NOUNS or bool(_stems(w) & nouns))
        and w not in _MEASURE
    )


def _compound(word: str) -> tuple[str, Any] | None:
    """A number word inside a word: "dreijährige" (a duration), "zehnprozentigen" (a percent)."""
    w = word.lower()
    if len(w) > 40:
        return None
    if (m := _LATIN_YEARS.fullmatch(w)) is not None:  # "trienal", "biennale", "triennial"
        return "duration", (_LATIN_PREFIX[m[1]], "year")
    for p in range(3, len(w) - 2):
        v = number_word_value(w[:p])
        if v is None or v < 2:
            continue
        if (u := time_unit(w[p:])) is not None:
            return "duration", (v, u)
        if _PERCENT_STEM.match(w[p:]):
            return "percent_compound", v
    return None


def _phrases(txt: _Text, a: int, b: int) -> list[str]:
    """The phrases of the number tokens a..b with a content word next to them (rule g); a run of
    more than eight tokens has none (linear cost)."""
    a, b = txt.run[a][0], txt.run[b][1]
    if b - a > 8:
        return []
    toks = txt.toks
    run = " ".join(t.text.lower() for t in toks[a : b + 1])
    out: list[str] = []
    left = a - 1 if a > 0 and toks[a - 1].text != ":" else a - 2
    for k, fmt in ((left, "{w} {r}"), (b + 1, "{r} {w}")):
        w = txt.word(k)
        if w and w not in _FUNCTION_WORDS and number_word_value(w) is None:
            out.append(fmt.format(w=w, r=run))
    return out


_BARE_DOLLAR = re.compile(r"(?<![A-Za-z])\$|dollars?(?![^\W\d_])", re.IGNORECASE)
_GAP = re.compile(r"[\s()\[\]/|\-]*")


@lru_cache(maxsize=512)
def _currency_code(token: str) -> str | None:
    """The ISO code of a currency token ("CAD", "$", "euros"), as the money reader reads it."""
    for probe in (f"{token} 1.00", f"1.00 {token}"):
        amounts = read_text(probe).amounts
        if len(amounts) == 1:
            return amounts[0].currency
    return None


def _currency_findings(txt: _Text) -> Iterable[_Num]:
    """Lead ruling E4 (narrowed): a second currency directly at one amount, with only blanks,
    brackets, a slash or a cell bar between ("USD 960.00 (CAD)", "960.00 USD/CAD"), unless it is
    the currency of a number next to it ("EUR 96.00 EUR 37.00"); and an amount read from a bare
    "$" or "dollars" (not "USD", "US$", "US dollars") in a text with any other currency ("Amount
    (CAD)" over "$960.00"). Never accepted."""
    r, norm = txt.reading, txt.norm
    spans = sorted(r.money_spans)
    if not spans or not r.amounts:
        return
    span_starts = [a for a, _ in spans]

    def is_percent(b: int) -> bool:
        q = bisect_right(span_starts, b - 1)
        return (
            q < len(spans)
            and 0 <= spans[q][0] - b <= 3
            and _currency_code(norm[spans[q][0] : spans[q][1]]) is None
        )

    # the amount spans in reading order, each with the currency the reader gave it
    amount_spans = [x for x in sorted(r.read_spans) if not is_percent(x[1])]
    if len(amount_spans) != len(r.amounts):
        amount_spans = []
    own = {x: m.currency for x, m in zip(amount_spans, r.amounts, strict=False)}
    starts = [a for a, _ in amount_spans]
    codes = {m.currency for m in r.amounts}
    bare = False
    for s, e in spans:
        code = _currency_code(norm[s:e])
        if code is None:
            continue
        codes.add(code)
        k = bisect_right(starts, s) - 1
        near = [amount_spans[q] for q in (k, k + 1) if 0 <= q < len(amount_spans)]
        near = [(a, b) for a, b in near if 0 <= ((s - b) if b <= s else (a - e)) <= 16]
        if all(own[x] != code for x in near):  # not the currency of a number next to it
            for a, b in near:
                lo, hi = (b, s) if b <= s else (e, a)
                gap = norm[lo:hi]
                q = bisect_right(span_starts, lo)
                while q < len(spans) and spans[q][1] <= hi:
                    gap = gap.replace(norm[spans[q][0] : spans[q][1]], "")
                    q += 1
                if _GAP.fullmatch(gap):
                    yield _Num("second_currency", None, norm[s:e])
                    break
        if (
            not bare
            and _BARE_DOLLAR.fullmatch(norm[s:e])
            and not re.search(r"\bU\.?S\.?\s*$", norm[max(0, s - 5) : s], re.IGNORECASE)
            and any(a <= e + 2 and s - 2 <= b for a, b in near)
        ):
            bare = True
    if bare and len(codes) > 1:
        yield _Num("two_currencies_with_a_bare_dollar", None, "$")


_EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+")


def _in_spans(spans: list[tuple[int, int]], a: int, b: int) -> bool:
    k = bisect_right(spans, (a, 1 << 62)) - 1
    return k >= 0 and spans[k][1] >= b


def _product_key(name: str) -> str:
    return " ".join(normalise(name).lower().split())


def _in_product_names(txt: _Text, products: set[str]) -> set[int]:
    """T11: the tokens inside a full product name of the evidence, repeated contiguously and
    case-insensitively ("Set of 6 glass tumblers"); a part of a name is none. Linear per name."""
    if not products:
        return set()
    low = txt.norm.lower()
    starts = [t.start for t in txt.toks]
    out: set[int] = set()
    for name in products:
        pattern = re.compile(
            r"(?<![^\W_])" + r"\s+".join(re.escape(w) for w in name.split()) + r"(?![^\W_])"
        )
        for m in pattern.finditer(low):
            k = bisect_right(starts, m.start()) - 1
            while 0 <= k < len(txt.toks) and txt.toks[k].start < m.end():
                if txt.toks[k].start >= m.start():
                    out.add(k)
                k += 1
    return out


def _numbers(txt: _Text, ev: NumberEvidence) -> Iterable[_Num]:
    """Every number of the text with its one role (S1); amounts, percentages and dates come from
    the shared readers."""
    r = txt.reading
    for m in r.amounts:
        if abs(m.amount_minor) >= 10**_MAX_DIGITS:  # U9: never str() or int() of such a run
            yield _Num("number", None, "an amount of more than eighteen digits")
            continue
        yield _Num(
            "amount",
            (m.amount_minor, m.currency),
            f"{m.currency} {m.amount_minor}",
            ("amount", m.amount_minor, m.currency),
        )
    for p in r.percentages:
        yield _Num("percentage", _pct(p), f"{_pct(p)} %", ("percentage", _pct(p)))
    for u in r.unreadable:
        yield _Num("unreadable", None, u, ("unreadable",))
    for s, e, d in txt.dates:  # "02/01/2026": two numbers <= 12 in either order
        swap = d.day <= 12 and d.month <= 12 and not re.search(r"[^\W\d_]", txt.norm[s:e])
        text = f"{d.year or ''}-{d.month}-{d.day}"
        yield _Num("date", (d.year, d.month, d.day), text, ("either_order",) if swap else ())
    yield from _currency_findings(txt)
    toks = txt.toks
    named = _in_product_names(txt, ev.products)
    mails = [(m.start(), m.end()) for m in _EMAIL.finditer(txt.norm)]
    for a, b in _chains_of(txt.toks):
        if a in txt.consumed:
            continue
        part = toks[a : b + 1]
        if all(q in named for q in range(a, b + 1)):
            continue  # T11: digits of a full product name of the evidence
        if _in_spans(mails, toks[a].start, toks[b].end):
            continue  # an e-mail address: the PII checks judge it

        if any(t.kind == "num" for t in part):
            if not all(txt.covered(t) for t in part if t.kind == "num"):
                n = _role(txt, ev, a, b)
                yield n if n.at >= 0 else replace(n, at=toks[a].start)
            continue
        k = a
        while k <= b:
            t, w = toks[k], toks[k].text.lower()
            if (
                t.kind != "word"
                or (w in AMBIGUOUS_NUMBER_WORDS and not _ambiguous_is_number(txt, k, ev.nouns))
                or (txt.word(k - 1), w) in _PERCENT_PHRASES  # "1 pour cent" is a percent
                or txt.covered(t)
                or k in txt.consumed
            ):
                k += 1
                continue
            nxt = txt.word(k + 1)  # "3 dozen", "de dozen." (Dutch boxes) vs "a dozen cartons"
            noun = w in _COUNT and (
                not nxt
                or nxt in _FUNCTION_WORDS
                or (
                    k > 0
                    and (
                        toks[k - 1].kind == "num" or number_word_value(txt.word(k - 1)) is not None
                    )
                )
            )
            v, last = (None, k) if noun else _value_word(txt, k)
            if v is not None and w in _DOZEN:  # E5: "a dozen cartons" is a multiple word
                yield _Num("fraction", tuple(_phrases(txt, k, k)), t.text, at=t.start)
                k = last + 1
                continue
            if v is not None:
                if v >= 2 or v == 0:  # A8: zero and null are checked; one is a known limit
                    n = _word_role(txt, ev, k, last, v)
                    yield n if n.at >= 0 else replace(n, at=t.start)
                k = last + 1
                continue
            o = ordinal_value(w) or 0
            plural = w.endswith("s") and (ordinal_value(w[:-1]) or 0) >= 2
            part_of = txt.word(k + 1) in _PARTITIVE or (
                txt.word(k + 1) in ("parte", "part") and txt.word(k + 2) in _PARTITIVE
            )
            quarter = w in ("quarter", "quarters") and part_of  # else a time unit (T10)
            if _FRACTION.fullmatch(w) or _tel(w) or quarter or plural or (o >= 2 and part_of):
                yield _Num("fraction", tuple(_phrases(txt, k, k)), t.text, at=t.start)
            elif (c := _compound(w)) is not None:
                yield _Num(*c, t.text) if c[0] == "duration" else _Num("number", None, t.text)
            elif _NUMBER_SHAPED.search(w) and (
                is_currency_word(txt.word(k + 1)) or is_currency_word(txt.word(k - 1))
            ):
                yield _Num("number", None, t.text)  # "zehntausend Euro": no reader reads it
            k += 1


def _tel(w: str) -> bool:  # "Fünftel", "Zehntel", "vijfde" is an ordinal
    return w.endswith("tel") and any(number_word_value(w[:-n]) for n in (3, 4))


def _role(txt: _Text, ev: NumberEvidence, a: int, b: int) -> _Num:
    """The one role of the digits at tokens a..b, from their form and position (S1). U1: what
    stands after the number decides first (a measure, a time unit, a goods noun), then the
    table column, the label, the list marker, the identifier, verbatim."""
    toks = txt.toks
    part = toks[a : b + 1]
    text = txt.norm[part[0].start : part[-1].end]
    low = text.lower()
    if any(t.kind == "num" and len(re.sub(r"\D", "", t.text)) > _MAX_DIGITS for t in part):
        return _Num("number", None, text[:40])  # never int() (S4)
    before = txt.word(a - 1)  # U2: directly before, never across a full stop or a bracket
    if _TIME.fullmatch(low):  # "12 April 14:00": the time after a date is a time
        return _Num("time", low.zfill(5), text)
    if is_month_word(before) or is_month_word(txt.word(b + 1)):
        return _Num("unreadable_date", None, text, ("unreadable_date",))
    if _ORDINAL_SUFFIX.fullmatch(low):
        return _Num("day", int(re.sub(r"\D", "", low)), text)
    nxt = toks[b + 1] if b + 1 < len(toks) else None  # "weighs 50 pounds": a measure (U5)
    if (
        nxt is not None
        and any(x <= nxt.start < y for x, y in txt.reading.weight_spans)
        and not txt.money_sentence(nxt.start)  # "The total is 960 pounds net" stays money
    ):
        digits_only = re.sub(r"\D", "", low)[:_MAX_DIGITS]
        unit = _MEASURE.get(txt.word(b + 1), "lb")
        return _Num("measure", (int(digits_only) if digits_only else 0, unit), text)
    if any(t.kind == "word" for t in part):
        return _lettered(txt, ev, a, b, low, text)
    nums = [t for t in part if t.kind == "num"]
    is_range = len(part) == 3 and len(nums) == 2 and part[1].text in _DASHES
    grouped = _GROUPED.fullmatch(text) is not None  # A5: "1,150", "1 150", "1.150"
    plain = grouped or (len(part) == 1 and nums[0].text.isdigit())
    cls, colon = _label_at(toks, a)
    after: tuple[str, str, list[int], bool] | None = None
    if plain:  # U1: the word after the number decides first
        after = _after(txt, b, ev.nouns)
        kind, unit, ends, direct = after
        n = int(re.sub(r"\D", "", text))
        if kind == "measure":
            return _Num("measure", (n, unit), text, at=part[0].start)
        if kind == "duration" or (kind == "goods" and (direct or cls is None)):
            num = _with_range(txt, kind, unit, n, ends, text, part[0].start)
            return replace(num, phrase=_goods_phrase(txt, a, b)) if num.role == "goods" else num
    header = txt.cells.get(a)
    if header is not None and len(nums) == 1:
        cell = _table_cell(header, text)
        if cell is not None:
            return cell
    if cls is not None and low.replace(".", "").isdigit():
        typed = f"{cls}:{low}"  # "SKU 7" needs a SKU 7, not a version 7 (U2)
        if not colon or typed in ev.idents:  # across a colon: a trusted identifier only
            return _Num("identifier", typed, text)
    ra, rb = txt.run[a][0], txt.run[b][1]
    digits = ""
    if rb - ra <= 8:  # S6: only a short run can be one identifier; amounts and dates are no part
        digits = "".join(
            c for t in toks[ra : rb + 1] if not txt.covered(t) for c in t.text if c.isdigit()
        )
    if len(digits) >= 6:  # T7: a long identifier needs no label
        q = ra - 1
        while q >= 0 and (txt.word(q) in _FUNCTION_WORDS or toks[q].text in "+(:"):
            q -= 1
        after_term = txt.word(q) in AMOUNT_NOUNS or is_commitment_sentence(txt.word(q) or "-")
        return _Num("long_identifier", (digits, after_term), text, at=part[0].start)
    day_month = _day_month(txt, part, b)
    if is_range or day_month is not None:
        kind, unit, _, _ = _after(txt, b, ev.nouns)
        ends = (
            (int(nums[0].text), int(nums[1].text))
            if is_range and all(n.text.isdigit() for n in nums)
            else None
        )
        if kind in ("duration", "goods") and ends is not None:
            return _Num(
                "range",
                (kind, unit if kind == "duration" else _unit_class(unit), ends),
                text,
                at=part[0].start,
            )
        if day_month is not None and kind in ("duration", "goods", "measure"):
            return _Num("verbatim", tuple(_phrases(txt, a, b)), text)  # U1: "5/11 pieces"
        if day_month is not None and txt.commitment(part[0].start) and not _date_slot(txt, a):
            return _Num("number", None, text)  # K3: "We will refund 8-12." is no date
        if day_month is not None:  # "12/01", "12-01", "12.01.": an evidence date in either order
            return _Num("day_month", (day_month, tuple(_phrases(txt, a, b))), text)
        return _Num("number", None, text)
    if not plain:
        return _Num("verbatim", tuple(_phrases(txt, a, b)), text)  # "30/70", "1,250.00", "7.5"
    n = int(re.sub(r"\D", "", text))
    if before in _WEEK_LABELS:
        return _Num("week", n, text)
    if a in txt.markers:  # U4
        return _Num("list", n, text)
    kind, unit, ends, _ = after if after is not None else _after(txt, b, ev.nouns)
    if kind in ("duration", "goods"):
        num = _with_range(txt, kind, unit, n, ends, text, part[0].start)
        return replace(num, phrase=_goods_phrase(txt, a, b)) if num.role == "goods" else num
    if (
        before in _DAY_WORDS
        or before in _WEEKDAYS
        or (before in ("the", "el") and txt.word(a - 2) in _THE_DAY)
    ):
        return _Num("day", n, text)
    if 1900 <= n <= 2100 and before in _YEAR_WORDS:
        return _Num("year", n, text)
    if kind == "unknown":  # T4: a finding unless verbatim; the detail says how to write it
        return _Num("unknown_noun", tuple(_phrases(txt, a, b)), text)
    return _Num("verbatim", tuple(_phrases(txt, a, b)), text)


def _lettered(txt: _Text, ev: NumberEvidence, a: int, b: int, low: str, text: str) -> _Num:
    """Digits glued to letters: a unit (U3, U5), a week, a multiple, a file name of an
    evidence document (U10) or an identifier of its kind (U2)."""
    if (m := _GLUED_UNIT.fullmatch(low)) is not None:
        n, unit = int(m[1]), m[2]
        if unit in ("h", "hr", "hrs", "d", "w"):
            u = {"d": "day", "w": "week"}.get(unit, "hour")
            return _Num("duration", (n, u), text, at=txt.toks[a].start)
        if unit in ("pcs", "x"):
            return _Num("goods", (n, "piece"), text, at=txt.toks[a].start)
        if unit == "%":
            return _Num("percentage", _pct(Decimal(n)), text, ("percentage", _pct(Decimal(n))))
        if unit == "k":
            return _Num("number", None, text)  # "5k": 5,000 without a currency
        return _Num("measure", (n, _MEASURE.get(unit, unit)), text, at=txt.toks[a].start)
    if (m := _PREFIX_UNIT.fullmatch(low)) is not None:
        if m[1] == "q":
            return _Num("number", None, text)  # a quarter: no evidence holds one
        return _Num("week", int(m[2]), text)
    if _unit_like(low):
        return _Num("number", None, text)  # "500EUR": an amount no reader read
    file = _DOC_FILE.fullmatch(low)
    value = file[1] if file is not None else low
    cls, colon = _label_at(txt.toks, a)
    if cls == "document" and _REF_KINDS[1][0].fullmatch(value):
        cls = "invoice"  # "commercial invoice INV-2026-2102" names the invoice itself
    if cls is not None:
        return _Num("identifier", f"{cls}:{value}", text, ("colon",) if colon else ())
    return _Num("identifier", value, text)


def _table_cell(header: str, text: str) -> _Num | None:
    """U8: a number in a table column by its header, matched by whole words; an amount word or
    a currency wins over a goods word; "SKU", "Article", "Item no." give the identifier."""
    words = re.findall(r"[^\W\d_]+|[%#€$£¥]", header.lower())
    low = text.lower()
    if set(words) & _SKU_HEADERS or ("item" in words and {"no", "nr", "number", "#"} & set(words)):
        return _Num("identifier", f"sku:{low}", text)
    plain = re.sub(r"[,\u00a0 ]", "", low)
    if not re.fullmatch(r"\d{1,15}(?:\.\d{1,4})?", plain):
        return None
    value = Decimal(plain)
    if (
        "%" in words
        or any(_PERCENT_STEM.match(w) for w in words)
        or (any(_DISCOUNT.fullmatch(w) for w in words) and not any(w in _COUNT for w in words))
    ):  # "Discount": a percentage column; "Cartons of discount" stays goods
        return _Num("percentage", _pct(value), text, ("percentage", _pct(value)))
    if any(_currency_code(w.upper()) is not None for w in words):
        return _Num("number", None, text)  # K4: an amount in a table needs its currency in the cell
    if any(w in AMOUNT_NOUNS and not _DISCOUNT.fullmatch(w) for w in words):
        return _Num("number", None, text)  # an amount without a currency
    goods = next(
        (w for w in words if w in _COUNT or w in _DOC_NOUNS or _TABLE_GOODS.fullmatch(w)), None
    )
    if goods is not None and value == value.to_integral_value():
        return _Num("goods", (int(value), _unit_class(goods)), text)
    return None


_DATE_PREP = frozenset(
    _words(
        "on by until till from before after since am bis ab vom zum le au du avant après jusqu "
        "el del hasta desde antes il dal entro prima dopo op tot vanaf voor na em até desde antes"
    )
)


def _date_slot(txt: _Text, a: int) -> bool:
    """K3: a day and month directly after a date preposition, a weekday or "the" after one."""
    w = txt.word(a - 1)
    if w in ("the", "der", "dem"):
        w = txt.word(a - 2)
    return w in _DATE_PREP or w in _WEEKDAYS


def _day_month(txt: _Text, part: list[Token], b: int) -> tuple[int, int] | None:
    """The two numbers of a day and month without a year ("12/01", "12-01", "12.01." with its
    closing dot), when they can be one in either order."""
    if len(part) == 3 and part[1].text in "-/" and all(t.kind == "num" for t in part[::2]):
        x, y = part[0].text, part[2].text
    elif (
        len(part) == 1
        and (m := re.fullmatch(r"(\d{1,2})\.(\d{1,2})", part[0].text)) is not None
        and b + 1 < len(txt.toks)
        and txt.toks[b + 1].text == "."
        and txt.glued(b + 1)
    ):
        x, y = m[1], m[2]
    else:
        return None
    if not (x.isdigit() and y.isdigit() and len(x) <= 2 and len(y) <= 2):
        return None
    d, m2 = int(x), int(y)
    if (1 <= d <= 31 and 1 <= m2 <= 12) or (1 <= m2 <= 31 and 1 <= d <= 12):
        return d, m2
    return None


def _ambiguous_is_number(txt: _Text, k: int, nouns: set[str]) -> bool:
    """R3a, A3, U6: a word that is an ordinary word too ("due", "sei", "once") counts as a number
    only directly before a time unit ("entro due settimane"), a goods noun ("sei cartoni", "once
    cajas") or a capitalised closed-class word ("due We will refund ..."); its value one stays a
    known limit."""
    v = number_word_value(txt.word(k))
    if v is None or v < 2:
        return False
    nxt = txt.toks[k + 1] if k + 1 < len(txt.toks) else None
    if nxt is None or nxt.kind != "word":
        return False
    low = nxt.text.lower()
    if _goods_noun(low, nouns):
        return True
    if low in _FUNCTION_WORDS:  # "Once an order": "an" is no time unit here
        return nxt.text[:1].isupper()
    return time_unit(low) is not None


def _goods_phrase(txt: _Text, a: int, b: int) -> str:
    """T1b: content word + partitive + number + noun, contiguous ("order of 20 cartons")."""
    w, p, noun = txt.word(a - 2), txt.word(a - 1), txt.word(b + 1)
    if w and noun and p in _PARTITIVE | {"von", "di"} and w not in _FUNCTION_WORDS:
        return f"{w} {p} {txt.toks[a].text} {noun}"
    return ""


def _with_range(
    txt: _Text, kind: str, unit: str, n: int, ends: list[int], text: str, at: int
) -> _Num:
    vals = [n]
    txt.consumed.update(ends)
    for q in ends:
        t = txt.toks[q]
        vals.append(int(t.text) if t.kind == "num" else (_value_word(txt, q)[0] or -1))
    unit = unit if kind == "duration" else _unit_class(unit)  # U5: goods by their unit
    if len(vals) > 1:
        return _Num("range", (kind, unit, tuple(vals)), text, at=at)
    return _Num(kind, (n, unit), text, at=at)


def _word_role(txt: _Text, ev: NumberEvidence, k: int, last: int, v: int) -> _Num:
    text = txt.norm[txt.toks[k].start : txt.toks[last].end]
    if txt.word(k - 1) in _WEEK_LABELS:
        return _Num("week", v, text)
    nxt = (
        txt.word(last + 2)
        if txt.toks[last + 1 : last + 2] and txt.toks[last + 1].text == "-"
        else txt.word(last + 1)
    )
    if _PERCENT_STEM.match(nxt):  # "five-percent", "fünf Prozent"
        return _Num("percentage", str(v), text, ("percentage", str(v)))
    kind, unit, ends, _ = _after(txt, last, ev.nouns)
    if kind == "measure":
        return _Num("measure", (v, unit), text, at=txt.toks[k].start)
    if kind in ("duration", "goods"):
        return _with_range(txt, kind, unit, v, ends, text, txt.toks[k].start)
    if kind == "unknown" and 2 <= v <= 12:
        return _Num("unchecked", v, text)  # known limit (S1 e)
    return _Num("verbatim", tuple(_phrases(txt, k, last)), text)


# --- the evidence ------------------------------------------------------------------------------
class NumberEvidence:
    """The values of a run's evidence by role. Built with `add_facts` (typed JSON, by field),
    `add_text` (a KB chunk or a policy text) and `add_buyer_text` (identifiers only)."""

    def __init__(self) -> None:
        self.money: set[tuple[int, str]] = set()
        self.percentages: set[str] = set()
        self.dates: set[tuple[int | None, int, int]] = set()
        self.times: set[str] = set()
        self.durations: set[tuple[int, str]] = set()
        self.ranges: set[tuple[str, str, tuple[int, ...]]] = set()
        self.goods: set[tuple[int, str]] = set()  # U5: (quantity, unit class or "" unnamed)
        self.measures: set[tuple[int, str]] = set()  # U5: (value, unit)
        self.text_goods: set[tuple[int, str]] = set()  # U12: goods of a KB chunk or policy text
        # U10: the claim-line quantities of the run's own create_claim (`kind: claim_line`); the
        # decision API replaces them with those of its approval's actions
        self.proposal_goods: set[tuple[int, str]] = set()
        self.buyer_idents: set[str] = set()  # U2, U3: identifiers only the buyer wrote
        self.buyer_goods: set[str] = set()  # T1b: the buyer's goods phrases
        self.digit_ids: set[str] = set()  # T7: identifiers of six or more digits, no separators
        self.idents: set[str] = set()
        self.nouns: set[str] = set()
        self.products: set[str] = set()  # T11: full product names, one identifier token each
        self.phrases: set[str] = set()
        self.addresses: set[str] = set()
        self.message_id: str | None = None

    def __repr__(self) -> str:
        return f"NumberEvidence(<{sum(len(getattr(self, k)) for k in _SETS)} values>)"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, NumberEvidence) and self.to_json() == other.to_json()

    __hash__ = None  # type: ignore[assignment]

    def accepts(self, n: _Num, txt: _Text | None = None) -> bool:
        """The one decision (S1): a number is accepted only by evidence of its role."""
        r, v = n.role, n.value
        committed = txt is not None and n.at >= 0 and txt.commitment(n.at)
        if r == "goods" and n.phrase in self.buyer_goods and not committed:  # T1b
            return True
        if r == "long_identifier":  # T7
            digits, after_term = v
            return digits in self.digit_ids and not (after_term and committed)
        if r == "goods":
            return self._goods(*v)
        if r == "measure":
            return v in self.measures
        if r == "identifier":  # U2: of its kind; across a colon only a trusted one
            kind, _, bare = str(v).partition(":")
            if kind == ANY_KIND:
                return bare in self.idents
            return v in self.idents or (n.key != ("colon",) and v in self.buyer_idents)
        if r in ("amount", "percentage", "time"):
            held: dict[str, set[Any]] = {
                "amount": self.money,
                "percentage": self.percentages,
                "time": self.times,
            }
            return v in held[r]
        if r == "date":
            y, m, d = v
            forms = {(m, d), (d, m)} if n.key == ("either_order",) else {(m, d)}
            return any((em, ed) in forms and (y is None or y == ey) for ey, em, ed in self.dates)
        if r == "day":
            return any(d == v for _, _, d in self.dates)
        if r == "day_month":
            (x, y), phrases = v
            return any({(d, m), (m, d)} & {(x, y)} for _, m, d in self.dates) or any(
                p in self.phrases for p in phrases
            )
        if r == "week":
            return any(date(y, m, d).isocalendar()[1] == v for y, m, d in self.dates if y)
        if r == "year":
            return any(y == v for y, _, _ in self.dates)
        if r == "duration":
            return v in self.durations
        if r == "range":  # an evidence range, or each end a single value of the evidence
            kind, unit, vals = v
            if v in self.ranges:
                return True
            return all(
                ((x, unit) in self.durations) if kind == "duration" else self._goods(x, unit)
                for x in vals
            )
        if r in ("verbatim", "fraction", "unknown_noun"):
            return bool(v) and any(p in self.phrases for p in v)
        return r in ("list", "unchecked")

    def text_only(self) -> NumberEvidence:
        """U12: the goods quantities of the KB chunks and policy texts only (the restricted
        path: any other goods or document quantity is account data)."""
        ev = NumberEvidence()
        ev.goods = set(self.text_goods)
        ev.message_id = self.message_id
        return ev

    def _goods(self, n: int, unit: str) -> bool:
        """U5: a quantity of the evidence with no unit named, or with the same unit."""
        held = self.goods | self.proposal_goods
        return (n, "") in held or (n, unit) in held

    # -- building (S2) --
    def add_facts(self, value: object, origin: str = "record") -> NumberEvidence:
        dump = getattr(value, "model_dump", None)
        if callable(dump):  # U11: a tool model as the drafter sees it
            value = dump(mode="json", by_alias=True)
        if isinstance(value, Mapping):
            m = cast(Mapping[str, Any], value)
            if m.get("kind") == CLAIM_LINE:  # U10: a quantity the run's own create_claim holds
                qty: object = m.get("qty_affected")
                if isinstance(qty, int) and not isinstance(qty, bool) and 0 < qty < 10**_MAX_DIGITS:
                    self.proposal_goods.add((qty, ""))
                return self
            if m.get("kind") == "order_not_found":
                origin = "not_found"
            elif "decision" in m and "policy_id" in m:
                origin = "policy"
        self._value(cast(object, value), None, "", origin)
        return self

    def _value(self, value: object, cur: str | None, key: str, origin: str) -> None:
        k = key.lower()
        if isinstance(value, Mapping):
            fields = cast(Mapping[str, Any], value)
            own = fields.get("currency")
            cur = own if isinstance(own, str) else cur
            for f, v in fields.items():
                if isinstance(v, int) and not isinstance(v, bool) and str(f).endswith("_minor"):
                    if cur:
                        self.money.add((v, cur))
                else:
                    self._value(v, cur, str(f), origin)
        elif isinstance(value, list | tuple):
            items = cast(Sequence[object], value)
            if k == "documents":  # U10: the count of documents of a tool result
                self.goods.add((len(items), "document"))
            for v in items:
                self._value(v, cur, key, origin)
        elif isinstance(value, bool) or value is None:
            return
        elif isinstance(value, int | float | Decimal) and _PCT_FIELD.search(k):
            self.percentages.add(_pct(Decimal(str(value))))
        elif isinstance(value, int):
            if abs(value) >= 10**_MAX_DIGITS:
                return  # U9: never str() of such a value
            unit = next((u for u in ("day", "week", "month", "year", "hour") if u in k), None)
            if unit:
                business = re.search(r"business|working", k) is not None  # U7
                self.durations.add((value, f"business_{unit}" if business else unit))
            elif (m := _MEASURE_FIELD.search(k)) is not None:  # U5: "weight_kg"
                self.measures.add((value, _MEASURE.get(m[1], m[1])))
            elif _INT_GOODS.search(k):
                named = next((c for c in ("pallet", "carton", "container") if f"{c}s" in k), "")
                self.goods.add((value, named))
            elif _INT_IDENT.search(k):
                self.idents.add(str(value))
                if (cls := _field_class(k)) is not None:
                    self.idents.add(f"{cls}:{value}")
                if value >= 100000:
                    self.digit_ids.add(str(value))
        elif isinstance(value, str):
            self._string(value, k, origin)

    def _string(self, s: str, k: str, origin: str) -> None:
        low = s.strip().lower()
        if len(low) <= 64 and " " not in low and any(c.isdigit() for c in low):
            self.idents.add(low)
            if (cls := _field_class(k)) is not None:
                self.idents.add(f"{cls}:{low}")
        self._digit_id(low)  # T7: "+49 40 1234567" compared without separators
        for c in low.split():
            c = c.strip(".,;:!?()[]\"'")
            if len(c) <= 64 and re.search(r"\d", c) and re.search(r"[^\W\d_]", c):
                self.idents.add(c)
        for value in _labelled(s):  # "PO 5120": digits after an identifier label, by kind
            self.idents.add(value)
            self._digit_id(value.partition(":")[2])
        if origin == "not_found" and k == "reference":
            self.idents.add(f"order:{low}")  # the order reference the buyer wrote (M6.5b)
        if _outside(k) or (origin == "not_found" and k == "reference"):
            return  # text from outside: the same identifier only
        if k in _PRODUCT:
            self.nouns |= {x for w in re.findall(r"[^\W\d_]{3,}", low) for x in _stems(w)}
            name = _product_key(s)
            content = [w for w in re.findall(r"[^\W\d_]+", name) if w not in _FUNCTION_WORDS]
            if len(content) >= 2 and len(name) <= 200:
                self.products.add(name)
            return
        if origin == "policy" or k in _PHRASE_FIELDS:
            self.add_text(s)
            return
        for m in _ISO_DT.finditer(s):
            self.dates.add((int(m[1]), int(m[2]), int(m[3])))
            if m[4]:
                self.times.add(m[4].zfill(5))
        if _field_class(k) is None and not _INT_IDENT.search(k):  # "so_no" is no web address
            self.addresses |= {_address(m[0]) for m in _ADDR.finditer(s) if _is_address(m)}

    def _digit_id(self, ident: str) -> None:
        digits = re.sub(r"[\s./+()-]", "", ident)
        if len(digits) >= 6 and digits.isdigit():
            self.digit_ids.add(digits)  # T7

    def add_text(self, text: str) -> NumberEvidence:
        """A trusted text (a KB chunk, a policy text): every number by its role."""
        txt = _Text(text)
        for n in _numbers(txt, self):
            self._add(n)
        for t in range(len(txt.toks)):
            if txt.toks[t].kind == "num":
                self.phrases.update(_phrases(txt, t, t))
        self.addresses |= {_address(m[0]) for m in _ADDR.finditer(txt.norm) if _is_address(m)}
        return self

    def _add(self, n: _Num) -> None:
        r, v = n.role, n.value
        if r == "amount":
            self.money.add(v)
        elif r == "percentage":
            self.percentages.add(v)
        elif r == "date":
            self.dates.add(v)
        elif r == "time":
            self.times.add(str(v).zfill(5))
        elif r == "duration":
            self.durations.add(v)
        elif r == "goods":
            self.goods.add(v)
            self.text_goods.add(v)  # U12: only `add_text` (KB chunks, policy text) comes here
        elif r == "measure":
            self.measures.add(v)
        elif r == "identifier":
            self.idents.add(v)
            cls, _, bare = v.partition(":")
            if bare and cls in _CLASSES:
                self.idents.add(bare)  # "SKU 7" in a trusted text is also a plain 7
            self._digit_id(bare or v)
        elif r == "range":
            self.ranges.add(v)  # its ends are no single values ("5-10 days" is no "5 days")
        elif r in ("verbatim", "fraction", "unknown_noun"):
            self.phrases.update(v)
        elif r == "long_identifier":
            self.digit_ids.add(v[0])

    def add_buyer_text(self, text: str) -> NumberEvidence:
        """The buyer's message: identifiers (U2, U3: never trusted across a colon; a token only
        with five characters or a reference format, never a unit), and goods quantities for the
        goods role (T1)."""
        norm = normalise(text)
        toks = [t for t in tokens(norm) if t.kind != "sp"]
        for a, b in _chains_of(toks):
            part = toks[a : b + 1]
            if not any(t.kind == "num" for t in part):
                continue
            value = norm[part[0].start : part[-1].end].lower()
            if len(value) > 64:
                continue
            cls, _ = _label_at(toks, a)
            if cls is not None and not _unit_like(value):
                self.buyer_idents.add(f"{cls}:{value}")
                self._digit_id(value)
            if _buyer_token(value):
                self.buyer_idents.add(value)
                kind = next((k for rx, k in _REF_KINDS if rx.fullmatch(value)), None)
                if kind is not None:  # "SO-2026-15039" names an order (U2, U3)
                    self.buyer_idents.add(f"{kind}:{value}")
        for n in _numbers(_Text(text), self):
            if n.role == "goods" and n.phrase:
                self.buyer_goods.add(n.phrase)
        return self

    # -- the snapshot --
    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"version": _VERSION, "message_id": self.message_id}
        for k in _SETS:
            values = cast(set[object], getattr(self, k))
            out[k] = sorted((_listed(x) for x in values), key=repr)
        return out

    @classmethod
    def from_json(cls, data: object, *, message_id: str | None = None) -> NumberEvidence:
        """The inverse of `to_json`; another version or shape, or the snapshot of another message
        (S3), raises ValueError."""
        if not isinstance(data, Mapping):
            raise ValueError("not an evidence snapshot")
        d = cast(Mapping[str, Any], data)
        if d.get("version") != _VERSION or set(d) != {"version", "message_id", *_SETS}:
            raise ValueError("not an evidence snapshot of this version")
        if message_id is not None and d["message_id"] != message_id:
            raise ValueError("the evidence snapshot of another message")
        ev = cls()
        try:
            ev.message_id = d["message_id"]
            ev.money = {(int(m), str(c)) for m, c in d["money"]}
            ev.percentages = {str(p) for p in d["percentages"]}
            ev.dates = {(y, int(m), int(dd)) for y, m, dd in d["dates"]}
            ev.times = {str(t) for t in d["times"]}
            ev.durations = {(int(n), str(u)) for n, u in d["durations"]}
            ev.ranges = {(str(k), str(u), tuple(int(x) for x in v)) for k, u, v in d["ranges"]}
            ev.goods = {(int(n), str(u)) for n, u in d["goods"]}
            ev.measures = {(int(n), str(u)) for n, u in d["measures"]}
            ev.text_goods = {(int(n), str(u)) for n, u in d["text_goods"]}
            ev.proposal_goods = {(int(n), str(u)) for n, u in d["proposal_goods"]}
            for k in (
                "idents",
                "buyer_idents",
                "buyer_goods",
                "digit_ids",
                "nouns",
                "products",
                "phrases",
                "addresses",
            ):
                setattr(ev, k, {str(s) for s in d[k]})
        except (TypeError, ValueError) as exc:
            raise ValueError("an evidence snapshot of the wrong shape") from exc
        return ev


def _listed(x: object) -> object:
    return list(cast(tuple[object, ...], x)) if isinstance(x, tuple) else x


def _is_address(m: re.Match[str]) -> bool:
    tld = (m["tld"] or "").lower()
    return not (tld in _DOC_EXT and not re.search(r"[/?#:]", m[0][m.end("tld") - m.start() :]))


def number_evidence_from(
    *,
    facts: Iterable[object] = (),
    kb_texts: Iterable[str] = (),
    buyer_texts: Iterable[str] = (),
    policy_texts: Iterable[str] = (),
    message_id: str | None = None,
) -> NumberEvidence:
    ev = NumberEvidence()
    ev.message_id = message_id
    for item in facts:
        ev.add_facts(item)
    for text in [*kb_texts, *policy_texts]:
        ev.add_text(text)
    for text in buyer_texts:
        ev.add_buyer_text(text)
    return ev


# --- the check ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class Untraced:
    kind: str
    text: str
    check: str = UNTRACED_NUMBER
    key: tuple[object, ...] = field(default=(), compare=False, repr=False)
    # in a sentence with a commitment term: account data for an unverified sender (T8)
    committed: bool = field(default=False, compare=False, repr=False)

    @property
    def detail(self) -> str:
        kind = self.kind.replace("_", " ")
        if self.kind == "unknown_noun":  # T4: reaches only the redraft
            return (
                f"{self.text[:40]}: a quantity before a word that names no goods of the"
                ' evidence; write it with a count noun ("40 pieces", "40 Stück") or with'
                " the product name as the evidence writes it"
            )
        if self.kind in ("identifier", "web_address", "long_identifier"):
            article = "an" if kind[0] in "aeiou" else "a"
            return f"{article} {kind} that the evidence of this run does not hold"
        shown = self.text.lower() if self.text.isalpha() else self.text  # a number word
        return f"{shown[:40]}: a {kind} that the evidence of this run does not hold"


def untraced_numbers(
    text: str, evidence: NumberEvidence, *, own_domains: Iterable[str] = ()
) -> list[Untraced]:
    """Every number and web address of `text` that `evidence` does not accept by its role. The
    check never raises (S4): a failure is one finding, so the reply is held."""
    try:
        txt = _Text(text)
        out = [
            Untraced(n.role, n.text, key=n.key, committed=n.at >= 0 and txt.commitment(n.at))
            for n in _numbers(txt, evidence)
            if not evidence.accepts(n, txt)
        ]
        own = {d.lower() for d in own_domains}
        links = [m[0] for m in _ADDR.finditer(txt.norm) if _is_address(m)]
        links += [m[1] or m[2] for m in _TARGET.finditer(text)]  # before tags are stripped
        for link in links:
            addr = _address(link)
            if addr not in evidence.addresses and _host(addr) not in own:
                out.append(Untraced("web_address", link))
        return list(dict.fromkeys(out))
    except Exception:  # S4: the check can never crash a run
        return [Untraced("check_failed", "the number check failed")]


def has_numbers(text: str) -> bool:
    """Whether a text has any number or address at all (a text without a snapshot fails closed
    if it has one)."""
    try:
        txt = _Text(text)
        return any(True for _ in _numbers(txt, NumberEvidence())) or bool(
            _ADDR.search(txt.norm) or _TARGET.search(text)
        )
    except Exception:  # S4
        return True


def without_specific(
    items: Iterable[Untraced],
    *,
    amounts: Iterable[tuple[int, str]] = (),
    percentages: Iterable[Decimal] = (),
    unreadable: bool = False,
    unreadable_date: bool = False,
) -> list[Untraced]:
    keys: set[tuple[object, ...]] = {("amount", m, c) for m, c in amounts}
    keys |= {("percentage", _pct(p)) for p in percentages}
    if unreadable:
        keys.add(("unreadable",))
    if unreadable_date:
        keys.add(("unreadable_date",))
    return [u for u in items if not u.key or u.key not in keys]


__all__ = [
    "CLAIM_LINE",
    "UNTRACED_NUMBER",
    "NumberEvidence",
    "Untraced",
    "has_numbers",
    "number_evidence_from",
    "time_unit",
    "untraced_numbers",
    "without_specific",
]
