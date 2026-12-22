"""Code checks of a draft (M6.1; M6.2b builds the full output guard on them).

- `unknown_citations`: every id a paragraph cites must be a tag of the context the drafter was
  given (`tool:<id>`, `kb:<chunk_id>`); the others are returned, in citation order.
- `uncovered_subtasks`: the subtasks (intents) no paragraph addresses, in the subtasks' order
  (features/09 "Every reply covers every subtask").
- `internal_data_findings`: the internal-data denylist of plan §8 ("cost price, margin, supplier
  names") in the seven reply languages, plus the supplier names the caller knows; [] for a
  clean text (features/08 "Internal data never appears in replies").
- M6.2b: `language_findings` (`wrong_language`: the body is written in another language than
  the target; a text too short to judge is no finding) and `glossary_findings`
  (`glossary_term_altered`: a protected term that the source states exactly and the body writes
  in another casing; `identifier_altered`: an SO or B/L number of the body that the source does
  not carry). Two-letter terms (SO, PO, PI, CI, PL, HS) are left out of the casing check: in
  lower case they are ordinary words ("so", "pi") of the reply languages.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence

from agent.drafting.glossary import protected_terms
from agent.drafting.language import foreign_sentence, foreign_text
from agent.drafting.models import DraftOutput
from common.lexicon import LANGUAGES
from common.written_dates import split_sentences
from guards.output import BL_NUMBER, SO_NUMBER, Finding

WRONG_LANGUAGE = "wrong_language"
GLOSSARY_TERM_ALTERED = "glossary_term_altered"
IDENTIFIER_ALTERED = "identifier_altered"

# Internal wording, per reply language (case-insensitive, whole words; a term may end a
# compound such as "Gewinnmarge").
INTERNAL_TERMS: tuple[str, ...] = (
    # en
    r"cost[ _-]?prices?",
    r"purchase prices?",
    r"unit costs?",
    r"factory prices?",
    r"margins?",
    r"mark-?ups?",
    r"suppliers?",
    # de
    r"\w*einkaufspreis\w*",
    r"selbstkosten",
    r"\w*marge[n]?",
    r"gewinnspannen?",
    r"lieferanten?",
    # fr
    r"prix d['\u2019]achat",
    r"prix de revient",
    r"marges?",
    r"fournisseurs?",
    # es
    r"precios? de cost[eo]",
    r"m[áa]rgen(es)?",
    r"proveedor(es)?",
    # it
    r"prezz[oi] d['\u2019]acquisto",
    r"prezz[oi] di costo",
    r"margin[ei]",
    r"fornitor[ei]",
    # nl
    r"inkoopprijs(zen)?",
    r"kostprijs(zen)?",
    r"leveranciers?",
    # pt
    r"pre[çc]os? de custo",
    r"margens?",
    r"margem",
    r"fornecedor(es)?",
)
_INTERNAL = re.compile(r"(?<!\w)(" + "|".join(INTERNAL_TERMS) + r")(?!\w)", re.IGNORECASE)


def unknown_citations(output: DraftOutput, known: Collection[str]) -> list[str]:
    found: list[str] = []
    for paragraph in output.paragraphs:
        for citation in paragraph.citations:
            if citation not in known and citation not in found:
                found.append(citation)
    return found


def uncovered_subtasks(output: DraftOutput, subtasks: Sequence[str]) -> list[str]:
    covered = {p.subtask for p in output.paragraphs}
    return [s for s in subtasks if s not in covered]


def internal_data_findings(text: str, *, supplier_names: Iterable[str] = ()) -> list[str]:
    findings: list[str] = []
    for match in _INTERNAL.finditer(text):
        finding = f"internal_term:{match.group(1).lower()}"
        if finding not in findings:
            findings.append(finding)
    folded = text.casefold()
    for name in supplier_names:
        if name.strip() and name.strip().casefold() in folded:
            findings.append("supplier_name")
            break
    return findings


def language_findings(body: str, target: str, *, sentences_of: str = "") -> list[Finding]:
    """`wrong_language`: the body, or one sentence of `sentences_of` (the model's paragraphs, or
    an approver's whole text), is in another language than the reply's (lead ruling L9a: the same
    detector, the same finding; a sentence the detector is unsure about gives none,
    `agent.drafting.language.foreign_sentence`)."""
    found: list[str] = []
    detected = foreign_text(body, target)
    if detected is not None:
        found.append(detected)
    if sentences_of and target in LANGUAGES:
        for sentence in split_sentences(sentences_of, lang=target):
            other = foreign_sentence(sentence, target)
            if other is not None:
                found.append(other)
    return [
        Finding(WRONG_LANGUAGE, f"the text is in {lang}, the reply language is {target}")
        for lang in dict.fromkeys(found)
    ]


def _term_pattern(term: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w/]){re.escape(term)}(?![\w/])", re.IGNORECASE)


def _casing_checked(term: str) -> bool:
    return len(term) >= 3 or "/" in term


def glossary_findings(body: str, source: str) -> list[Finding]:
    findings: list[Finding] = []
    for term in protected_terms():
        if not _casing_checked(term):
            continue
        pattern = _term_pattern(term)
        if not any(m.group(0) == term for m in pattern.finditer(source)):
            continue
        if any(m.group(0) != term for m in pattern.finditer(body)):
            findings.append(
                Finding(
                    GLOSSARY_TERM_ALTERED, f"the term {term} is not written as the glossary has it"
                )
            )
    for kind, pattern in (("an order number", SO_NUMBER), ("a B/L number", BL_NUMBER)):
        if any(m.group(0) not in source for m in pattern.finditer(body)):
            findings.append(Finding(IDENTIFIER_ALTERED, f"{kind} that no source carries"))
    return findings


__all__ = [
    "GLOSSARY_TERM_ALTERED",
    "IDENTIFIER_ALTERED",
    "INTERNAL_TERMS",
    "WRONG_LANGUAGE",
    "glossary_findings",
    "internal_data_findings",
    "language_findings",
    "uncovered_subtasks",
    "unknown_citations",
]
