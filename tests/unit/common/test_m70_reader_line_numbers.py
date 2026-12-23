"""M7.0, owner ruling 2026-12-23: the reader of reply numbers computes its line numbers in linear
time and decides exactly what it decided before. "Frozen" means what the reader decides, not how
fast it runs.

`reference` is the old computation, kept here as the definition of a line number. The cost itself
is `tests/unit/agent/test_m6g3_poison_addresses_cost.py` [nums lines], unchanged.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from common import reply_numbers
from common.reply_numbers import commitment_number_findings, reply_evidence_from

LANGUAGES = ("en", "de", "fr", "es", "it", "nl", "pt")


def reference(norm: str, starts: Sequence[int]) -> list[int]:
    return [norm.count("\n", 0, s) for s in starts]


# Only "\n" ends a line for the reader; the other line ends must not count.
texts = st.text(st.one_of(st.sampled_from("\n\r\v\f\x85\u2028\u2029| -:5a"), st.characters()))


@given(texts, st.data())
@example("", None)
@example("\n\n\n", None)
def test_property_the_line_numbers_equal_the_old_computation(
    text: str, data: st.DataObject | None
) -> None:
    every = list(range(len(text) + 1))
    assert reply_numbers._line_numbers(text, every) == reference(text, every)  # pyright: ignore
    if data is not None:  # any order, with repetitions
        starts = data.draw(st.lists(st.integers(0, len(text))))
        assert reply_numbers._line_numbers(text, starts) == reference(text, starts)  # pyright: ignore


replies = st.lists(
    st.sampled_from(
        [
            "We will refund you:", "We will refund EUR 40.00 today.", "| Item | Total |",
            "|---|---|", "| Cakestand | 77 |", "| Refund | 12.50 |", "- 3 pieces", "- 15",
            "Wir erstatten Ihnen:", "Nous vous remboursons 30.", "77", "", " ", "5 of 6.",
            "Your credit is 20 %.", "On 12 January 2027 we send 4 boxes.", "\u2028", "Total: 9\r",
        ]
    ),
    max_size=14,
).map("\n".join)  # fmt: skip


@given(replies, st.sampled_from(LANGUAGES))
def test_property_the_findings_equal_those_with_the_old_computation(text: str, lang: str) -> None:
    evidence = reply_evidence_from(buyer_texts=["I ordered 6 pieces, invoice 77."], lang=lang)
    now = commitment_number_findings(text, evidence, lang=lang)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(reply_numbers, "_line_numbers", reference)
        assert commitment_number_findings(text, evidence, lang=lang) == now
