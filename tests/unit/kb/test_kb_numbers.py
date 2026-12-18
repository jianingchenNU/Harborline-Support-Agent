"""Number coverage (F): every amount, percentage, duration in a published KB document is in the
statements register. Needs kb/ and fails until it exists.
"""

from __future__ import annotations

from typing import Any

from fakes.kb_docs import KbDoc, published, superseded, uncovered_hits

Entry = dict[str, Any]


def test_f_every_number_in_a_published_document_is_in_a_register_wording(
    kb_docs: list[KbDoc], statements: list[Entry]
) -> None:
    pub = published(kb_docs)
    assert pub, "no published documents"
    misses: list[str] = []
    for d in pub:
        wordings = [e["wording"] for e in statements if (e["doc_id"], e["version"]) == d.key]
        for h in uncovered_hits(d.body, wordings, d.body_line_offset):
            misses.append(f"{d.path.name}:{h.line}: {h.kind} {h.text!r} is in no register wording")
    assert not misses, "\n".join(misses)


def test_f_documents_left_out_of_f_are_exactly_the_superseded_ones(kb_docs: list[KbDoc]) -> None:
    scanned = {d.key for d in published(kb_docs)}
    left_out = {d.key for d in kb_docs} - scanned
    assert left_out == {d.key for d in superseded(kb_docs)}
    assert left_out == {("claims-returns-policy", "v4")}
    # every document has a known status, so nothing is skipped silently
    assert {d.status for d in kb_docs} <= {"published", "superseded"}
