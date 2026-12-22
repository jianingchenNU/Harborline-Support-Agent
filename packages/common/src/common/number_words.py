"""Number words and ordinal words of the seven reply languages, generated (M6 gate round 3).

The cardinal words 0 to 999 and the thousands up to 9,999 are generated per language from the
units, teens, tens and hundreds, in the forms the languages write as one word ("zweihundert",
"novecentosessanta", "tweeëntwintig", "veinticinco") and in the parts of the forms they write with
a hyphen or as several words ("twenty-five", "quatre-vingt-dix", "nine hundred and sixty", "vinte e
um"): a hyphenated word is a number word when every part is one or a joiner. Ordinals are
generated from the cardinals by each language's suffix rule ("zwölften", "douzième",
"dodicesimo", "twaalfde") plus the irregular ones ("first", "dritte", "premier", "tercero").
Accented words also count without their accents and with the German ASCII spellings
("dreissig", "fuenf", "zwoelf").

- `number_word_value(word)`: the value of a cardinal word (one word, hyphen parts joined by value
  rules are not summed: a hyphenated word has the value of its parts only when it is a whole
  generated form), or None.
- `is_number_word(word)`: a cardinal word or a hyphenated run of cardinal parts and joiners.
- `is_ordinal_word(word)`: an ordinal word, or a hyphenated run ending in one.
"""

from __future__ import annotations

import unicodedata
from functools import lru_cache

JOINERS = frozenset({"and", "und", "et", "y", "e", "en"})
SCALES = frozenset(
    {
        "hundred", "hundreds", "thousand", "thousands", "million", "millions", "billion",
        "billions", "dozen", "dozens",
        "hundert", "tausend", "millionen", "milliarde", "milliarden", "dutzend",
        "cent", "cents", "mille", "milliard", "milliards", "douzaine",
        "cien", "ciento", "cientos", "mil", "millón", "millones", "docena",
        "cento", "mila", "milione", "milioni", "dozzina",
        "honderd", "duizend", "miljoen", "miljoenen", "miljard", "dozijn",
        "cem", "milhão", "milhões", "dúzia",
    }
)  # fmt: skip


def _plain(word: str) -> str:
    folded = unicodedata.normalize("NFKD", word)
    return "".join(c for c in folded if not unicodedata.combining(c))


def _ascii_de(word: str) -> str:
    return word.replace("ß", "ss").replace("ü", "ue").replace("ö", "oe").replace("ä", "ae")


# --- English --------------------------------------------------------------------------------------
_EN_UNITS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
             "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
             "eighteen", "nineteen"]  # fmt: skip
_EN_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def _en() -> dict[str, int]:
    out: dict[str, int] = {}
    for n in range(100):
        if n < 20:
            out[_EN_UNITS[n]] = n
        else:
            t, u = divmod(n, 10)
            out[_EN_TENS[t] if u == 0 else f"{_EN_TENS[t]}-{_EN_UNITS[u]}"] = n
    out.update({"hundred": 100, "thousand": 1000, "million": 10**6, "billion": 10**9,
                "dozen": 12, "fourty": 40})  # fmt: skip
    return out


_EN_ORD_IRREGULAR = {"one": "first", "two": "second", "three": "third", "five": "fifth",
                     "eight": "eighth", "nine": "ninth", "twelve": "twelfth"}  # fmt: skip


def _en_ordinal(word: str) -> str:
    if word in _EN_ORD_IRREGULAR:
        return _EN_ORD_IRREGULAR[word]
    if word.endswith("y"):
        return word[:-1] + "ieth"
    return word + "th"


# --- German ---------------------------------------------------------------------------------------
_DE_UNITS = ["null", "eins", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht", "neun",
             "zehn", "elf", "zwölf", "dreizehn", "vierzehn", "fünfzehn", "sechzehn", "siebzehn",
             "achtzehn", "neunzehn"]  # fmt: skip
_DE_TENS = ["", "", "zwanzig", "dreißig", "vierzig", "fünfzig", "sechzig", "siebzig", "achtzig",
            "neunzig"]  # fmt: skip


def _de_below_100(n: int) -> str:
    if n < 20:
        return _DE_UNITS[n]
    t, u = divmod(n, 10)
    if u == 0:
        return _DE_TENS[t]
    return ("ein" if u == 1 else _DE_UNITS[u]) + "und" + _DE_TENS[t]


def _de_below_1000(n: int) -> list[str]:
    h, rest = divmod(n, 100)
    if h == 0:
        return [_de_below_100(n)]
    heads = ["hundert", "einhundert"] if h == 1 else [_DE_UNITS[h] + "hundert"]
    tail = "" if rest == 0 else ("eins" if rest == 1 else _de_below_100(rest))
    return [head + tail for head in heads]


def _de() -> dict[str, int]:
    out: dict[str, int] = {}
    for n in range(1000):
        for w in _de_below_1000(n):
            out[w] = n
    for k in range(1, 10):
        heads = ["tausend", "eintausend"] if k == 1 else [_DE_UNITS[k] + "tausend"]
        for rest in range(1000):
            tails = [""] if rest == 0 else _de_below_1000(rest)
            for head in heads:
                for tail in tails:
                    out[head + tail] = k * 1000 + rest
    out.update({"ein": 1, "eine": 1, "einen": 1, "million": 10**6, "millionen": 10**6,
                "milliarde": 10**9, "dutzend": 12})  # fmt: skip
    return out


def _de_ordinal_stems(word: str, n: int) -> list[str]:
    irregular = {1: ["erst"], 3: ["dritt"], 7: ["siebt", "siebent"], 8: ["acht"]}
    if n in irregular and word in (_DE_UNITS[n], "ein", "eins"):
        return irregular[n]
    if 1 <= n % 100 <= 19 and n >= 100 and word.endswith(_DE_UNITS[n % 100]):
        # "hundertzwölft": the last part decides
        last = n % 100
        stem = word[: len(word) - len(_DE_UNITS[last])]
        return [stem + s for s in _de_ordinal_stems(_DE_UNITS[last], last)]
    if n < 20:
        return [word + "t"]
    return [word + "st"]


# --- French ---------------------------------------------------------------------------------------
_FR_WORDS = {
    "zéro": 0, "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6,
    "sept": 7, "huit": 8, "neuf": 9, "dix": 10, "onze": 11, "douze": 12, "treize": 13,
    "quatorze": 14, "quinze": 15, "seize": 16, "vingt": 20, "vingts": 20, "trente": 30,
    "quarante": 40, "cinquante": 50, "soixante": 60, "septante": 70, "huitante": 80,
    "octante": 80, "nonante": 90, "cent": 100, "cents": 100, "mille": 1000, "million": 10**6,
    "millions": 10**6, "milliard": 10**9, "douzaine": 12,
}  # fmt: skip


def _fr() -> dict[str, int]:
    out = dict(_FR_WORDS)
    for t, name in ((20, "vingt"), (30, "trente"), (40, "quarante"), (50, "cinquante"),
                    (60, "soixante")):  # fmt: skip
        for u in range(1, 10 if t < 60 else 20):
            unit = [k for k, v in _FR_WORDS.items() if v == u and k not in ("une",)]
            if u >= 17:
                unit = [f"dix-{_FR_UNIT_NAME[u - 10]}"]
            for name_u in unit:
                if u in (1, 11):
                    out[f"{name}-et-{name_u}"] = t + u
                out[f"{name}-{name_u}"] = t + u
    out["quatre-vingts"] = out["quatre-vingt"] = 80
    for u in range(1, 20):
        name_u = _FR_UNIT_NAME[u] if u < 17 else f"dix-{_FR_UNIT_NAME[u - 10]}"
        out[f"quatre-vingt-{name_u}"] = 80 + u
    out["soixante-dix"] = 70
    for u in (7, 8, 9):
        out[f"dix-{_FR_UNIT_NAME[u]}"] = 10 + u
    return out


_FR_UNIT_NAME = {1: "un", 2: "deux", 3: "trois", 4: "quatre", 5: "cinq", 6: "six", 7: "sept",
                 8: "huit", 9: "neuf", 10: "dix", 11: "onze", 12: "douze", 13: "treize",
                 14: "quatorze", 15: "quinze", 16: "seize"}  # fmt: skip


def _fr_ordinal(word: str) -> list[str]:
    last = word.rsplit("-", 1)[-1]
    head = word[: len(word) - len(last)]
    if last in ("un", "une") and head:
        return [head + "unième"]
    if last == "un":
        return ["premier", "première"]
    if last == "cinq":
        stem = "cinqu"
    elif last == "neuf":
        stem = "neuv"
    elif last.endswith("e") or last in ("vingts", "cents"):
        stem = last[:-1]
    else:
        stem = last
    forms = [head + stem + "ième"]
    if last == "deux":
        forms += ["second", "seconde"]
    return forms


# --- Spanish --------------------------------------------------------------------------------------
_ES_SMALL = ["cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve",
             "diez", "once", "doce", "trece", "catorce", "quince", "dieciséis", "diecisiete",
             "dieciocho", "diecinueve", "veinte", "veintiuno", "veintidós", "veintitrés",
             "veinticuatro", "veinticinco", "veintiséis", "veintisiete", "veintiocho",
             "veintinueve"]  # fmt: skip
_ES_TENS = {30: "treinta", 40: "cuarenta", 50: "cincuenta", 60: "sesenta", 70: "setenta",
            80: "ochenta", 90: "noventa"}  # fmt: skip
_ES_HUNDREDS = {100: "cien", 200: "doscientos", 300: "trescientos", 400: "cuatrocientos",
                500: "quinientos", 600: "seiscientos", 700: "setecientos", 800: "ochocientos",
                900: "novecientos"}  # fmt: skip


def _es() -> dict[str, int]:
    out = {w: n for n, w in enumerate(_ES_SMALL)}
    out.update({"un": 1, "una": 1, "veintiún": 21, "veintiuna": 21})
    out.update({w: n for n, w in _ES_TENS.items()})
    for n, w in _ES_HUNDREDS.items():
        out[w] = n
        if w.endswith("os"):
            out[w[:-2] + "as"] = n
    out.update({"ciento": 100, "cientos": 100, "mil": 1000, "millón": 10**6, "millones": 10**6,
                "docena": 12})  # fmt: skip
    return out


_ES_ORDINALS = {
    "primero": 1, "primera": 1, "primer": 1, "segundo": 2, "segunda": 2, "tercero": 3,
    "tercera": 3, "tercer": 3, "cuarto": 4, "cuarta": 4, "quinto": 5, "quinta": 5, "sexto": 6,
    "sexta": 6, "séptimo": 7, "séptima": 7, "octavo": 8, "octava": 8, "noveno": 9, "novena": 9,
    "décimo": 10, "décima": 10, "undécimo": 11, "duodécimo": 12, "decimotercero": 13,
    "vigésimo": 20, "vigésima": 20, "trigésimo": 30, "trigésima": 30, "centésimo": 100,
    "milésimo": 1000,
}  # fmt: skip


# --- Italian --------------------------------------------------------------------------------------
_IT_SMALL = ["zero", "uno", "due", "tre", "quattro", "cinque", "sei", "sette", "otto", "nove",
             "dieci", "undici", "dodici", "tredici", "quattordici", "quindici", "sedici",
             "diciassette", "diciotto", "diciannove"]  # fmt: skip
_IT_TENS = ["", "", "venti", "trenta", "quaranta", "cinquanta", "sessanta", "settanta", "ottanta",
            "novanta"]  # fmt: skip


def _it_below_100(n: int) -> str:
    if n < 20:
        return _IT_SMALL[n]
    t, u = divmod(n, 10)
    if u == 0:
        return _IT_TENS[t]
    tens = _IT_TENS[t][:-1] if u in (1, 8) else _IT_TENS[t]
    unit = "tré" if u == 3 else _IT_SMALL[u]
    return tens + unit


def _it_below_1000(n: int) -> list[str]:
    h, rest = divmod(n, 100)
    if h == 0:
        return [_it_below_100(n)]
    head = "cento" if h == 1 else _IT_SMALL[h] + "cento"
    if rest == 0:
        return [head]
    tail = _it_below_100(rest)
    forms = [head + tail]
    if tail.startswith("o"):  # "centotto" / "centootto"
        forms.append(head[:-1] + tail)
    if rest == 3:
        forms.append(head + "tre")
    return forms


def _it() -> dict[str, int]:
    out: dict[str, int] = {}
    for n in range(1000):
        for w in _it_below_1000(n):
            out[w] = n
            if w.endswith("tré"):
                out[w[:-1] + "e"] = n
    for k in range(1, 10):
        head = "mille" if k == 1 else _IT_SMALL[k] + "mila"
        for rest in range(1000):
            for tail in [""] if rest == 0 else _it_below_1000(rest):
                out[head + tail] = k * 1000 + rest
    out.update({"un": 1, "una": 1, "mila": 1000, "milione": 10**6, "milioni": 10**6,
                "dozzina": 12})  # fmt: skip
    return out


_IT_ORD_IRREGULAR = {"primo": 1, "secondo": 2, "terzo": 3, "quarto": 4, "quinto": 5, "sesto": 6,
                     "settimo": 7, "ottavo": 8, "nono": 9, "decimo": 10}  # fmt: skip


def _it_ordinal(word: str) -> str:
    if word.endswith("tré") or (word.endswith("tre") and len(word) > 3):
        return word[:-1] + "eesimo"
    if word.endswith("sei"):
        return word + "esimo"
    return word[:-1] + "esimo"


# --- Dutch ----------------------------------------------------------------------------------------
_NL_SMALL = ["nul", "een", "twee", "drie", "vier", "vijf", "zes", "zeven", "acht", "negen",
             "tien", "elf", "twaalf", "dertien", "veertien", "vijftien", "zestien", "zeventien",
             "achttien", "negentien"]  # fmt: skip
_NL_TENS = ["", "", "twintig", "dertig", "veertig", "vijftig", "zestig", "zeventig", "tachtig",
            "negentig"]  # fmt: skip


def _nl_below_100(n: int) -> list[str]:
    if n < 20:
        return [_NL_SMALL[n]]
    t, u = divmod(n, 10)
    if u == 0:
        return [_NL_TENS[t]]
    unit = _NL_SMALL[u]
    joiner = "ën" if unit.endswith("e") else "en"
    forms = [unit + joiner + _NL_TENS[t]]
    if joiner == "ën":
        forms.append(unit + "en" + _NL_TENS[t])
    return forms


def _nl_below_1000(n: int) -> list[str]:
    h, rest = divmod(n, 100)
    if h == 0:
        return _nl_below_100(n)
    head = "honderd" if h == 1 else _NL_SMALL[h] + "honderd"
    tails = [""] if rest == 0 else _nl_below_100(rest)
    return [head + t for t in tails]


def _nl() -> dict[str, int]:
    out: dict[str, int] = {}
    for n in range(1000):
        for w in _nl_below_1000(n):
            out[w] = n
    for k in range(1, 10):
        head = "duizend" if k == 1 else _NL_SMALL[k] + "duizend"
        for rest in range(1000):
            for tail in [""] if rest == 0 else _nl_below_1000(rest):
                out[head + tail] = k * 1000 + rest
    out.update({"één": 1, "miljoen": 10**6, "miljard": 10**9, "dozijn": 12})
    return out


_NL_ORD_IRREGULAR = {"een": "eerste", "drie": "derde", "acht": "achtste"}


def _nl_ordinal(word: str, n: int) -> str:
    for base, ordinal in _NL_ORD_IRREGULAR.items():
        if word == base:
            return ordinal
    if n % 100 in (1, 8) and n > 100 and n % 100 < 20:
        return word + "ste"
    return word + ("de" if n % 100 < 20 and n < 100 else "ste")


# --- Portuguese -----------------------------------------------------------------------------------
_PT_WORDS = {
    "zero": 0, "um": 1, "uma": 1, "dois": 2, "duas": 2, "três": 3, "quatro": 4, "cinco": 5,
    "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10, "onze": 11, "doze": 12, "treze": 13,
    "catorze": 14, "quatorze": 14, "quinze": 15, "dezasseis": 16, "dezesseis": 16,
    "dezassete": 17, "dezessete": 17, "dezoito": 18, "dezanove": 19, "dezenove": 19,
    "vinte": 20, "trinta": 30, "quarenta": 40, "cinquenta": 50, "sessenta": 60, "setenta": 70,
    "oitenta": 80, "noventa": 90, "cem": 100, "cento": 100, "duzentos": 200, "duzentas": 200,
    "trezentos": 300, "trezentas": 300, "quatrocentos": 400, "quatrocentas": 400,
    "quinhentos": 500, "quinhentas": 500, "seiscentos": 600, "seiscentas": 600,
    "setecentos": 700, "setecentas": 700, "oitocentos": 800, "oitocentas": 800,
    "novecentos": 900, "novecentas": 900, "mil": 1000, "milhão": 10**6, "milhões": 10**6,
    "dúzia": 12,
}  # fmt: skip
_PT_ORDINALS = {
    "primeiro": 1, "segundo": 2, "terceiro": 3, "quarto": 4, "quinto": 5, "sexto": 6,
    "sétimo": 7, "oitavo": 8, "nono": 9, "décimo": 10, "vigésimo": 20, "trigésimo": 30,
    "quadragésimo": 40, "quinquagésimo": 50, "centésimo": 100, "milésimo": 1000,
}  # fmt: skip


@lru_cache(maxsize=1)
def _tables() -> tuple[dict[str, int], dict[str, int]]:
    """(cardinal word -> value, ordinal word -> value), lower case, with plain variants."""
    cardinals: dict[str, int] = {}
    ordinals: dict[str, int] = {}
    en, de, fr, es, it, nl = _en(), _de(), _fr(), _es(), _it(), _nl()
    for table in (en, de, fr, es, it, nl, _PT_WORDS):
        for w, n in table.items():
            cardinals.setdefault(w, n)
    for w, n in en.items():
        if n < 100:
            last = w.rsplit("-", 1)[-1]
            head = w[: len(w) - len(last)]
            ordinals[head + _en_ordinal(last)] = n
    ordinals.update({"hundredth": 100, "thousandth": 1000})
    for w, n in de.items():
        if n == 0 or w in ("ein", "eine", "einen", "million", "millionen", "milliarde",
                           "dutzend"):  # fmt: skip
            continue
        for stem in _de_ordinal_stems(w, n):
            for ending in ("e", "en", "er", "es", "em"):
                ordinals[stem + ending] = n
    for w, n in fr.items():
        if 0 < n < 1000 and w not in ("une", "douzaine"):
            for form in _fr_ordinal(w):
                ordinals[form] = n
                ordinals[form + "s"] = n
    ordinals.update({"centième": 100, "millième": 1000})
    for w, n in _ES_ORDINALS.items():
        ordinals[w] = n
        ordinals[w + "s"] = n
    for w, n in es.items():  # "doceavo", "onceavo"
        if 10 < n < 100 and w.endswith("e"):
            ordinals[w + "avo"] = n
            ordinals[w[:-1] + "avo"] = n
    for w, n in _IT_ORD_IRREGULAR.items():
        for ending in ("o", "a", "i", "e"):
            ordinals[w[:-1] + ending] = n
    for w, n in it.items():
        if 10 < n < 10000 and w not in ("un", "una", "mila", "milione", "milioni", "dozzina"):
            base = _it_ordinal(w)
            for ending in ("o", "a", "i", "e"):
                ordinals[base[:-1] + ending] = n
    for w, n in nl.items():
        if 0 < n < 10000 and w not in ("één", "miljoen", "miljard", "dozijn"):
            ordinals[_nl_ordinal(w, n)] = n
    ordinals["eerste"] = 1
    for w, n in _PT_ORDINALS.items():
        for ending in ("o", "a", "os", "as"):
            ordinals[w[:-1] + ending] = n
    for table in (cardinals, ordinals):
        for w, n in list(table.items()):
            for variant in (_plain(w), _ascii_de(w)):
                table.setdefault(variant, n)
    return cardinals, ordinals


def number_word_value(word: str) -> int | None:
    """The value of a generated cardinal word ("zweihundert" 200, "twenty-five" 25), or None."""
    return _tables()[0].get(word.lower())


@lru_cache(maxsize=8192)
def is_number_word(word: str) -> bool:
    """A cardinal word, or a hyphenated run of cardinal words and joiners ("vingt-et-un")."""
    lower = word.lower()
    cardinals = _tables()[0]
    if lower in cardinals:
        return True
    parts = [p for p in lower.split("-") if p]
    return (
        len(parts) > 1
        and all(p in cardinals or p in JOINERS for p in parts)
        and any(p not in JOINERS for p in parts)
    )


@lru_cache(maxsize=8192)
def is_ordinal_word(word: str) -> bool:
    """An ordinal word, or a hyphenated run of cardinals ending in one ("twenty-first")."""
    lower = word.lower()
    _, ordinals = _tables()
    if lower in ordinals:
        return True
    parts = [p for p in lower.split("-") if p]
    return (
        len(parts) > 1
        and parts[-1] in ordinals
        and all(p in _tables()[0] or p in JOINERS for p in parts[:-1])
    )


def ordinal_value(word: str) -> int | None:
    return _tables()[1].get(word.lower())


__all__ = [
    "JOINERS",
    "SCALES",
    "is_number_word",
    "is_ordinal_word",
    "number_word_value",
    "ordinal_value",
]
