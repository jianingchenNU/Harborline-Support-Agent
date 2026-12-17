"""The fixed Bitext sample (M3.9): intent map, the pure sampler, the committed file, licence.

Needs only the implementation (evals/bitext/*, data/licenses/REPORT.md), no recording.
"""

from __future__ import annotations

import random
import re
from collections import Counter
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent.classification import IntentId
from agent.llm.cassette import scan_for_credentials
from fakes.eval_support import LICENSE_REPORT, SAMPLE_MD, SAMPLE_PATH, evals_mod, sample_rows

INTENTS = {i.value for i in IntentId}

# data.md §4 "Intent mapping from D2 (Bitext -> Harborline)", transcribed. Rows with ONE
# Harborline target and named Bitext intents only. The rows that name several targets
# (delivery_options, get_invoice, check_invoice, complaint) cannot be a 1:1 map and are not in it;
# "account intents" are not enumerated in the table (see ACCOUNT_CANDIDATES).
DATA_MD_SINGLE_TARGET: dict[str, str] = {
    "track_order": "order_status",
    "delivery_period": "order_status",
    "payment_issue": "invoice_payment_inquiry",
    "check_payment_methods": "invoice_payment_inquiry",
    "cancel_order": "order_cancellation",
    "check_cancellation_fee": "order_cancellation",
    "change_order": "order_modification",
    "change_shipping_address": "order_modification",
    "set_up_shipping_address": "order_modification",
    "get_refund": "refund_request",
    "track_refund": "refund_request",
    "check_refund_policy": "refund_request",
    "contact_human_agent": "other",
    "contact_customer_service": "other",
    "newsletter_subscription": "other",
    "registration_problems": "other",
    "review": "other",
}
MULTI_TARGET_ROWS = {"delivery_options", "get_invoice", "check_invoice", "complaint"}
ACCOUNT_CANDIDATES = {
    "create_account",
    "delete_account",
    "edit_account",
    "switch_account",
    "recover_password",
    "place_order",
}

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
URL_HOST = re.compile(r"https?://([^/\s:?#\"'<>)]+)", re.IGNORECASE)


def sample_mod() -> Any:
    return evals_mod("bitext.sample")


# --- the intent map ---------------------------------------------------------------------------


def test_intent_map_holds_the_single_target_rows_of_data_md() -> None:
    m = sample_mod().INTENT_MAP
    for bitext, ours in DATA_MD_SINGLE_TARGET.items():
        assert m.get(bitext) == ours, bitext


def test_intent_map_leaves_out_the_rows_with_several_targets() -> None:
    assert not MULTI_TARGET_ROWS & set(sample_mod().INTENT_MAP)


def test_intent_map_extras_are_account_negatives_mapped_to_other() -> None:
    m = sample_mod().INTENT_MAP
    extras = set(m) - set(DATA_MD_SINGLE_TARGET)
    assert extras <= ACCOUNT_CANDIDATES, sorted(extras - ACCOUNT_CANDIDATES)
    assert all(m[k] == "other" for k in extras)


def test_every_target_is_a_valid_intent_id_and_per_intent_is_ten() -> None:
    mod = sample_mod()
    assert set(mod.INTENT_MAP.values()) <= INTENTS
    assert mod.PER_INTENT == 10
    assert isinstance(mod.SEED, int)


# --- the pure sampler -------------------------------------------------------------------------

# Columns of the Hugging Face dataset: `instruction` (the utterance) and `intent`.
UTT, INT = "instruction", "intent"


def synthetic_rows(counts: dict[str, int]) -> list[dict[str, str]]:
    return [
        {UTT: f"{intent} utterance number {i}", INT: intent, "category": "X", "response": "r"}
        for intent, n in counts.items()
        for i in range(n)
    ]


MAP = {"track_order": "order_status", "get_refund": "refund_request", "review": "other"}


def sample(rows: list[dict[str, str]], seed: int = 7, per_intent: int = 5) -> list[dict[str, Any]]:
    return sample_mod().stratified_sample(rows, seed=seed, per_intent=per_intent, intent_map=MAP)


def test_sampler_takes_at_most_per_intent_of_each_mapped_intent() -> None:
    rows = synthetic_rows({"track_order": 40, "get_refund": 40, "review": 3, "unmapped_x": 50})
    out = sample(rows)
    counts = Counter(r["bitext_intent"] for r in out)
    assert counts == {"track_order": 5, "get_refund": 5, "review": 3}  # fewer where fewer exist
    assert all(r["expected"] == MAP[r["bitext_intent"]] for r in out)
    assert "unmapped_x" not in counts


def test_sampler_rows_come_from_the_input_and_ids_are_stable() -> None:
    rows = synthetic_rows({"track_order": 30, "get_refund": 30})
    out = sample(rows)
    assert {r["utterance"] for r in out} <= {r[UTT] for r in rows}
    assert [r["id"] for r in out] == [f"bx-{i:04d}" for i in range(1, len(out) + 1)]
    assert len({r["utterance"] for r in out}) == len(out)
    for r in out:
        assert set(r) == {"id", "utterance", "bitext_intent", "expected"}


def test_sampler_is_deterministic_whatever_the_input_order() -> None:
    rows = synthetic_rows({"track_order": 40, "get_refund": 40, "review": 12})
    first = sample(rows)
    shuffled = list(rows)
    random.Random(1).shuffle(shuffled)  # noqa: S311
    assert sample(shuffled) == first
    assert sample(list(rows)) == first


def test_a_different_seed_picks_a_different_sample_when_there_is_a_choice() -> None:
    rows = synthetic_rows({"track_order": 200, "get_refund": 200})
    assert sample(rows, seed=1) != sample(rows, seed=2)


def test_sampler_with_nothing_to_sample_returns_nothing() -> None:
    assert sample([]) == []
    assert sample(synthetic_rows({"unmapped_x": 9})) == []


@settings(max_examples=40, deadline=None)
@given(
    counts=st.dictionaries(
        st.sampled_from(["track_order", "get_refund", "review", "unmapped_a", "unmapped_b"]),
        st.integers(min_value=0, max_value=25),
    ),
    per_intent=st.integers(min_value=1, max_value=8),
    seed=st.integers(min_value=0, max_value=2**31),
)
def test_sampler_properties(counts: dict[str, int], per_intent: int, seed: int) -> None:
    rows = synthetic_rows(counts)
    out = sample_mod().stratified_sample(rows, seed=seed, per_intent=per_intent, intent_map=MAP)
    got = Counter(r["bitext_intent"] for r in out)
    assert set(got) <= set(MAP)
    for intent in MAP:
        assert got.get(intent, 0) == min(per_intent, counts.get(intent, 0))
    shuffled = list(rows)
    random.Random(seed).shuffle(shuffled)  # noqa: S311
    again = sample_mod().stratified_sample(
        shuffled, seed=seed, per_intent=per_intent, intent_map=MAP
    )
    assert again == out


# --- the committed sample ---------------------------------------------------------------------


def test_committed_sample_is_at_most_200_lines_and_at_most_ten_per_intent() -> None:
    rows = sample_rows()
    assert 0 < len(rows) <= 200
    counts = Counter(r["bitext_intent"] for r in rows)
    assert max(counts.values()) <= 10
    assert set(counts) == set(sample_mod().INTENT_MAP), "every mapped intent must be sampled"


def test_committed_sample_rows_follow_the_map_and_ids_are_ordered() -> None:
    rows = sample_rows()
    m = sample_mod().INTENT_MAP
    for r in rows:
        assert set(r) == {"id", "utterance", "bitext_intent", "expected"}
        assert r["expected"] == m[r["bitext_intent"]], r["id"]
        assert r["expected"] in INTENTS
    ids = [r["id"] for r in rows]
    assert all(re.fullmatch(r"bx-\d{4}", i) for i in ids)
    assert ids == [f"bx-{n:04d}" for n in range(1, len(rows) + 1)]


def test_committed_sample_utterances_are_clean() -> None:
    text = SAMPLE_PATH.read_text(encoding="utf-8")
    assert scan_for_credentials(text) == []
    hosts = [m.group(1).lower() for m in EMAIL.finditer(text)]
    hosts += [m.group(1).lower() for m in URL_HOST.finditer(text)]
    assert [h for h in hosts if not h.endswith(".example")] == []
    for r in sample_rows():
        assert r["utterance"].strip(), r["id"]
        assert len(r["utterance"]) <= 500, r["id"]


def test_committed_sample_has_no_duplicate_utterance() -> None:
    utterances = [r["utterance"] for r in sample_rows()]
    assert len(set(utterances)) == len(utterances)


# --- licence notice ---------------------------------------------------------------------------


def test_sample_md_records_source_licence_attribution_seed_counts_and_date() -> None:
    text = SAMPLE_MD.read_text(encoding="utf-8")
    assert "Bitext-customer-support-llm-chatbot-training-dataset" in text  # source dataset
    assert "CDLA-Sharing-1.0" in text
    assert re.search(r"https://\S+", text), "a licence URL"
    assert "Bitext" in text
    assert re.search(r"attribution", text, re.IGNORECASE)
    assert re.search(rf"seed\D{{0,20}}{sample_mod().SEED}\b", text, re.IGNORECASE)
    assert re.search(r"\b20\d{2}-\d{2}-\d{2}\b", text), "the date"
    counts = Counter(r["bitext_intent"] for r in sample_rows())
    for intent, n in counts.items():
        lines = [ln for ln in text.splitlines() if intent in ln]
        assert any(re.search(rf"(?<!\d){n}(?!\d)", ln.replace(intent, "")) for ln in lines), (
            intent,
            n,
        )


def test_licence_report_has_the_bitext_entry_with_what_is_redistributed() -> None:
    text = LICENSE_REPORT.read_text(encoding="utf-8")
    assert "Bitext" in text
    assert "CDLA-Sharing-1.0" in text
    assert "evals/bitext/sample.jsonl" in text
    assert re.search(r"attribution", text, re.IGNORECASE)


@pytest.mark.parametrize("name", ["sample.py", "SAMPLE.md", "sample.jsonl"])
def test_bitext_files_exist(name: str) -> None:
    assert (SAMPLE_PATH.parent / name).is_file()
