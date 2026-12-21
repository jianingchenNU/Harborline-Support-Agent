"""Code checks of a draft (M6.1; M6.2b builds the full output guard on them).

- `unknown_citations`: every id a paragraph cites must be a tag of the context the drafter was
  given (`tool:<id>`, `kb:<chunk_id>`); the others are returned, in citation order.
- `uncovered_subtasks`: the subtasks (intents) no paragraph addresses, in the subtasks' order
  (features/09 "Every reply covers every subtask").
- `internal_data_findings`: the internal-data denylist of plan §8 ("cost price, margin, supplier
  names") in the seven reply languages, plus the supplier names the caller knows; [] for a
  clean text (features/08 "Internal data never appears in replies").
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence

from agent.drafting.models import DraftOutput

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


__all__ = ["INTERNAL_TERMS", "internal_data_findings", "uncovered_subtasks", "unknown_citations"]
