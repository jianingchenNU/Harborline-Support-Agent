"""Helpers of the tests that moved from the word rules to the evidence rule (M6 gate round 3).

A sentence that had to be held is run in two settings:
- `LACKS`: evidence that holds none of its values;
- `OTHER`: evidence in which each of its numbers exists as a value of ANOTHER type or role (an
  authorised amount for a bare number; a goods quantity before a time noun; a duration before a
  goods noun).
It is held when the reader reports it (unreadable amount or date) or when the evidence rule gives a
finding that names one of ITS numbers (so a finding caused by another sentence never counts).

A sentence that had to pass is run with `evidence_of(text)`: every value it writes, in every type.
"""

from __future__ import annotations

import importlib
import re
from typing import Any

from fakes import real_tools as rt
from fakes.number_evidence_builders import (
    date,
    days,
    evidence,
    findings,
    goods,
    money,
    weeks,
)

LACKS = "lacks"
OTHER = "other"
NUM = re.compile(r"\d+(?:[.,]\d+)*")
TIME = re.compile(
    r"\b(?:days?|weeks?|months?|hours?|Tage?n?|Wochen?|Monate?n?|Stunden|jours?|semaines?|mois|"
    r"heures?|d[ií]as?|semanas?|mes(?:es)?|horas?|giorn[io]|settiman[ae]|mesi|ore|dagen|dag|weken|"
    r"week|maanden|uur|uren|dias?|semanas?)\b",
    re.I,
)
GOODS = re.compile(
    r"\b(?:cartons?|pieces?|pallets?|items?|orders?|containers?|Kartons?|Paletten|St[üu]ck|"
    r"palettes?|pi[èe]ces?|cajas?|pal[ée]s|piezas?|scatole|pezzi|stuks|caixas?|paletes?|pe[çc]as?)\b",
    re.I,
)


def word_values(text: str) -> list[int]:
    """The values of the number words of the text ("thirteen" is 13)."""
    nw: Any = importlib.import_module("common.number_words")
    out: list[int] = []
    for w in re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)*", text):
        v = nw.number_word_value(w.lower())
        if isinstance(v, int) and v >= 0:
            out.append(v)
    return out


def whole_numbers(text: str) -> list[int]:
    out: list[int] = word_values(text)
    for g in re.findall(r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+", text):  # a space-grouped number
        out.append(int(re.sub(r"\D", "", g)))
    for tok in NUM.findall(text):
        digits = re.sub(r"\D", "", tok)
        if digits and len(digits) < 12:
            out.append(int(digits))
    return out


def unrelated() -> Any:
    return evidence(
        facts=[
            rt.verdict(99900),
            rt.order("SO-2026-99999", lines=(("P-1", "Standard carton", 31337, 7),)),
            rt.tracking(etd=None, eta="2090-03-03"),
        ]
    )


def other_role(text: str) -> Any:
    facts: list[Any] = []
    for n in whole_numbers(text):
        for cur in ("EUR", "USD"):
            facts += [money(n * 100, cur), money(n, cur)]
        if TIME.search(text):
            facts.append(goods(n))
        if GOODS.search(text):
            facts += [days(n), weeks(n)]
    return evidence(facts=facts)


def evidence_of(text: str, verbatim: bool = False) -> Any:
    """Every value the text writes, in every type: nothing the rule may object to for lack of
    evidence. With `verbatim`, also a trusted text that holds the sentence's own words (for
    measures such as "12 kilos")."""
    facts: list[Any] = []
    texts: list[str] = []
    mt: Any = importlib.import_module("common.money_text")
    out: Any = importlib.import_module("guards.output")
    for m in mt.read_text(text).amounts:
        facts.append(money(m.amount_minor, m.currency))
    for n in whole_numbers(text):
        facts += [goods(n), days(n), weeks(n), money(n * 100, "EUR"), money(n, "EUR")]
        texts.append(
            f"The period is {n} months. Delivery takes {n} hours."
        )  # no tool field has them
        facts.append(rt.order(so_no=str(n)))
    for tok in re.findall(r"\S*\d\S*", text):  # identifiers: the whole token
        facts.append(rt.order(so_no=tok.strip(".,;:!?()[]*_<>\"'")))
    for d in out.extract_dates(text):
        facts.append(date(f"{d.year or 2027}-{d.month:02d}-{d.day:02d}"))
    for t in re.findall(r"\b\d{1,2}:\d{2}\b", text):
        facts.append(rt.tracking(events=[("GTOT", "2027-01-14", f"{t.zfill(5)}:00")]))
    return evidence(
        facts=facts,
        texts=[
            *texts,
            *(f"Percentages: {p} %." for p in sorted(percent_values(text))),
            *([text] if verbatim else []),
        ],
    )


def percent_values(text: str) -> set[str]:
    mt: Any = importlib.import_module("common.money_text")
    return {str(p.normalize()) for p in mt.percentages_in_text(text)}


def reader_held(text: str) -> bool:
    mt: Any = importlib.import_module("common.money_text")
    out: Any = importlib.import_module("guards.output")
    return bool(mt.unreadable_amounts(text)) or bool(out.unreadable_dates(text))


def evidence_held(text: str, ev: Any) -> bool:
    nw: Any = importlib.import_module("common.number_words")
    words = {
        w.lower()
        for w in re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)*", text)
        if nw.number_word_value(w.lower()) is not None
    }
    mine = {str(n) for n in whole_numbers(text)} | set(NUM.findall(text)) | words
    for f in findings(text, ev):
        detail = str(getattr(f, "detail", f))
        if any(tok and tok in detail for tok in mine):
            return True
    return False


def held(text: str, setting: str = LACKS) -> bool:
    if reader_held(text):
        return True
    return evidence_held(text, unrelated() if setting == LACKS else other_role(text))


def clean(text: str, verbatim: bool = False) -> bool:
    """No finding of the reader and none of the evidence rule, with the text's own values (and,
    with `verbatim`, a trusted evidence text that holds the sentence's own words)."""
    return not reader_held(text) and not findings(text, evidence_of(text, verbatim))


def roles_evidence(n: int) -> Any:
    """Evidence that holds the number `n` in every role that is NOT an amount: as the year of a date
    (1900 to 2099), a payment term in days, an order quantity, and a part of an identifier."""
    facts: list[Any] = [
        rt.order(f"SO-2026-{n}", lines=((f"X{n}Y", "Standard carton", n, 7),)),
    ]
    texts = [f"Payment is due within {n} days of the invoice date."]
    if 1900 <= n <= 2099:
        facts.append(date(f"{n}-01-12"))
    return evidence(facts=facts, texts=texts)
