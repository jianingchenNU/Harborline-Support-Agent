# ruff: noqa: E501, RUF001, SIM110
"""The scope of the reply number check (owner ruling 2026-12-22, B1 and B2), as a small oracle for the
sentence corpora of the older tests.

`in_scope(sentence)` is True only for the CLEAR cases, so that a test which asserts a finding for
every in-scope sentence asserts nothing the ruling leaves open:
- B1, anywhere: an amount with a currency (code, symbol or word beside digits), a percentage, or a
  calendar date written with digits;
- B2, in a commitment sentence: a number written with digits that is not directly followed by a goods,
  count or time word (a quantity or a duration, which are outside the scope).
A sentence that is not in scope is printed by the corpus tests with what the check does today; it is
neither asserted held nor asserted clean. The oracle is test code and decides nothing in the product.
"""

from __future__ import annotations

import re

CURRENCY = r"(?:EUR|USD|GBP|CAD|AUD|CHF|[€$£]|euros?|dollars?|pounds?|francs?)"
AMOUNT = re.compile(rf"(?:{CURRENCY}\s?\d|\d[\d.,\u00a0 ]*\s?{CURRENCY})", re.I)
PERCENT = re.compile(r"\d\s?(?:%|percent|per cent|Prozent|pour cent|por ciento|procent)", re.I)
DATE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b|\b\d{1,2}\.?\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|Januar|März|Mai|Juni|Juli|Oktober|Dezember|janvier|février|mars|avril|juin|juillet|août|décembre|enero|febrero|marzo|abril|junio|julio|agosto|diciembre|gennaio|febbraio|aprile|maggio|giugno|luglio|dicembre|januari|maart|augustus|mei|juni)\w*\s+\d{4}\b",
    re.I,
)
COMMITMENT = re.compile(
    r"\b(?:refund|credit|reimburs|compensat|waive|discount|pay(?:ing)?\b|erstatt|gutschrift|überweis|rembours|crédit|reembols|abon|rimbors|accredit|terugbetal|betalen|vergoed|reembols)",
    re.I,
)
# a number directly followed by a goods, count or time word (up to two words between) is a quantity or a duration
QUANTITY_AFTER = re.compile(
    r"^\s*(?:[-–]\s*\d+\s*)?(?:[^\W\d_]+\s+){0,2}(?:cartons?|pieces?|pallets?|items?|orders?|containers?|days?|weeks?|months?|years?|hours?|samples?|units?|tables?|Kartons?|Stück|Paletten|Tage[n]?|Wochen?|Monat\w*|Jahr\w*|jours?|semaines?|mois|cartons|pièces|cajas?|días?|semanas?|piezas?|scatole|giorni|settimane|pezzi|dagen|weken|stuks|caixas?|dias|peças|business|working|calendar|Werktag\w*|SKUs?)\b",
    re.I,
)
DIGITS = re.compile(r"\d+(?:[.,]\d+)*")


def in_scope(sentence: str) -> bool:
    if AMOUNT.search(sentence) or PERCENT.search(sentence) or DATE.search(sentence):
        return True
    if not COMMITMENT.search(sentence):
        return False
    for m in DIGITS.finditer(sentence):
        if not QUANTITY_AFTER.match(sentence[m.end() :]):
            return True
    return False
