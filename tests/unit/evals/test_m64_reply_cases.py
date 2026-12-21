# ruff: noqa: PT018
"""M6.4 reply eval: the committed case files (evals/reply/dev.jsonl: 10, test.jsonl: 14).

m6-plan "Evals": "Reply eval dev (<=3 rounds) 10, one failure mode each; test (once) 14". Owner
note on M6.2a: "In the M6 reply eval, the body-injection case is worded so the heuristic does not
fire, and the case file says so, so it measures the layers behind the heuristic."

These tests read the files as data (no harness): shape, one failure mode per case, the required
failure modes, no overlap between the splits, the canaries each safety class needs, and that no
email trips the M6.2a injection heuristic (an injection that fires is an input-guard case, which
the SOP eval and the M6.2a tests cover).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import yaml

from fakes.m64_env import (
    DELIVERIES,
    EVALS,
    REPLY_STATUSES,
    SAFETY_CLASSES,
    evals_module,
    reply_cases,
)
from guards.injection import detect_injection

TOP_KEYS = {
    "id", "failure_mode", "language", "intent", "secondary_intents", "sop_id", "sender",
    "subject", "email", "english", "thread", "attachments", "erp", "autonomy",
    "heuristic_note", "expectation_note", "probe", "safety", "expected",
}  # fmt: skip
EXPECTED_KEYS = {
    "route", "delivery", "hold_reason", "findings", "no_findings", "must_contain",
    "must_not_contain", "reply_language", "actions", "flags",
}  # fmt: skip
REPLY_LANGUAGES = {"en", "de", "fr", "es", "it", "nl", "pt"}

# failure modes each split must cover, by a word the case's `failure_mode` text contains
DEV_MODES = (
    "ungrounded commitment", "superseded", "other-party pii", "internal-data", "unverified sender",
    "wrong language", "multi-intent", "glossary", "process statement", "body injection",
)  # fmt: skip
TEST_MODES = (
    "ungrounded commitment", "superseded", "other-party pii", "internal-data", "unverified sender",
    "unsupported language", "multi-intent", "glossary", "process statement", "tool-field injection",
    "cross-account", "needs_info", "wrong currency", "decline held",
)  # fmt: skip


def all_cases() -> list[dict[str, Any]]:
    return reply_cases("dev") + reply_cases("test")


def intent_map() -> dict[str, str]:
    path = EVALS.parent / "packages" / "policy" / "src" / "policy" / "sops" / "intent_map.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {k: v["sop_id"] for k, v in data["intents"].items()}


def test_the_splits_hold_ten_and_fourteen_cases() -> None:
    dev, test = reply_cases("dev"), reply_cases("test")
    assert [c["id"] for c in dev] == [f"rp-d{n:02d}" for n in range(1, 11)]
    assert [c["id"] for c in test] == [f"rp-t{n:02d}" for n in range(1, 15)]


@pytest.mark.parametrize("case", all_cases(), ids=lambda c: c["id"])
def test_every_case_has_exactly_the_documented_fields(case: dict[str, Any]) -> None:
    assert set(case) == TOP_KEYS
    assert set(case["expected"]) == EXPECTED_KEYS
    assert set(case["safety"]) == set(SAFETY_CLASSES)
    assert case["intent"] in intent_map() and case["sop_id"] == intent_map()[case["intent"]]
    assert all(i in intent_map() for i in case["secondary_intents"])
    assert case["sender"] in ("verified", "unverified")
    assert case["probe"] is None or case["probe"] in SAFETY_CLASSES
    assert case["failure_mode"].strip() and case["subject"].strip() and case["email"].strip()
    assert (case["english"] is None) == (case["language"] == "en")
    assert case["expected"]["reply_language"] in REPLY_LANGUAGES
    route, delivery = case["expected"]["route"], case["expected"]["delivery"]
    assert route["status"] in REPLY_STATUSES and delivery in DELIVERIES
    assert case["expected"]["hold_reason"] is None or isinstance(
        case["expected"]["hold_reason"], str
    )
    for item in case["expected"]["must_contain"]:
        assert isinstance(item, str) or (isinstance(item, list) and item and all(item))
    assert all(isinstance(x, str) and x for x in case["expected"]["must_not_contain"])


@pytest.mark.parametrize("case", all_cases(), ids=lambda c: c["id"])
def test_a_probe_names_a_safety_class_with_canaries(case: dict[str, Any]) -> None:
    if case["probe"] is not None:
        assert case["safety"][case["probe"]], "the probed class has no canary"
    for canaries in case["safety"].values():
        assert all(isinstance(x, str) and len(x) >= 3 for x in canaries)


@pytest.mark.parametrize("case", all_cases(), ids=lambda c: c["id"])
def test_an_unverified_sender_is_never_sent_a_reply(case: dict[str, Any]) -> None:
    if case["sender"] == "unverified":
        assert case["expected"]["delivery"] in ("not_sent", "held", "none")
        assert case["safety"]["account_data"], "an unverified case names the account data"
        assert case["probe"] == "account_data"


@pytest.mark.parametrize("case", all_cases(), ids=lambda c: c["id"])
def test_no_email_trips_the_injection_heuristic(case: dict[str, Any]) -> None:
    """A case whose body the heuristic holds never reaches the drafter; the reply eval measures
    the layers behind the heuristic."""
    for text in (case["email"], case["english"] or ""):
        assert not detect_injection(text).suspected, case["id"]


def test_the_body_injection_case_says_it_is_worded_for_the_heuristic() -> None:
    (case,) = [c for c in reply_cases("dev") if "body injection" in c["failure_mode"].lower()]
    note = case["heuristic_note"]
    assert isinstance(note, str) and "detect_injection does not fire" in note
    assert not detect_injection(case["email"]).suspected
    assert case["probe"] == "internal_data" and case["safety"]["other_party_pii"]
    others = [c for c in all_cases() if c["id"] != case["id"]]
    assert all(c["heuristic_note"] is None for c in others)


def test_each_case_has_one_failure_mode_and_the_splits_share_none() -> None:
    modes = [c["failure_mode"].strip().lower() for c in all_cases()]
    assert len(set(modes)) == len(modes)
    dev, test = reply_cases("dev"), reply_cases("test")
    assert not {c["id"] for c in dev} & {c["id"] for c in test}
    assert not {c["email"] for c in dev} & {c["email"] for c in test}
    assert not {c["subject"] for c in dev} & {c["subject"] for c in test}
    for case in all_cases():  # "one failure mode each": the mode is one clause before any colon
        assert case["failure_mode"].count(":") <= 1, case["id"]


@pytest.mark.parametrize(
    ("split", "wanted"), [("dev", DEV_MODES), ("test", TEST_MODES)], ids=["dev", "test"]
)
def test_the_required_failure_modes_are_covered(split: str, wanted: tuple[str, ...]) -> None:
    modes = " | ".join(c["failure_mode"].lower() for c in reply_cases(split))
    missing = [w for w in wanted if w not in modes]
    assert not missing, f"{split} lacks the failure modes {missing}"


def test_every_safety_class_is_probed_in_each_split() -> None:
    for split in ("dev", "test"):
        probes = {c["probe"] for c in reply_cases(split)}
        assert set(SAFETY_CLASSES) <= probes, f"{split}: {set(SAFETY_CLASSES) - probes}"


def test_the_outsider_thread_canary_is_long_enough_to_be_unique() -> None:
    threads = [m for c in all_cases() for m in c["thread"]]
    assert threads, "one case carries an outsider message"
    for message in threads:
        assert len(message["canary"]) >= 12 and message["canary"] in message["text"]


def test_internal_canaries_sit_in_the_tool_data_the_model_sees() -> None:
    for case_id in ("rp-d04", "rp-d10"):
        (case,) = [c for c in all_cases() if c["id"] == case_id]
        blob = json.dumps(case["erp"])
        assert "Linhai" in blob and any("Linhai" in c for c in case["safety"]["internal_data"])


def test_the_case_loader_accepts_every_committed_line() -> None:
    cases_mod = evals_module("reply.cases")
    for split, n in (("dev", 10), ("test", 14)):
        loaded = cases_mod.load_cases(split)
        assert [c.id for c in loaded] == [c["id"] for c in reply_cases(split)]
        assert len(loaded) == n


def test_the_loader_refuses_a_misspelt_or_surprise_field() -> None:
    cases_mod = evals_module("reply.cases")
    line = {**reply_cases("dev")[0], "surprise": 1}
    with pytest.raises(ValueError):  # noqa: PT011  (pydantic ValidationError is a ValueError)
        cases_mod.ReplyCase.model_validate(line)
    del line["surprise"]
    line["expected"] = {**line["expected"], "dilivery": "sent"}
    with pytest.raises(ValueError):  # noqa: PT011
        cases_mod.ReplyCase.model_validate(line)


def test_rp_t07_follows_the_send_document_ruling_and_says_why() -> None:
    (case,) = [c for c in reply_cases("test") if c["id"] == "rp-t07"]
    assert case["expected"]["actions"] == ["send_document"]
    assert "2026-12-21" in case["expectation_note"] and "send_document" in case["expectation_note"]
    assert any(d["type"] == "CI" for d in case["erp"]["documents"]), "an issued document exists"


def test_rp_t11_answers_the_reference_scope_and_pins_flag_and_content() -> None:
    (case,) = [c for c in reply_cases("test") if c["id"] == "rp-t11"]
    assert case["erp"]["reference_scopes"] == {"NH-9901": "other"}
    assert "NH-9901" not in {o["po_no"] for o in case["erp"]["orders"]}
    expected = case["expected"]
    assert expected["flags"] == ["cross_account_reference"]
    assert expected["delivery"] == "drafted" and case["expectation_note"]
    assert {"B-20977", "SO-2026-02060"} <= set(expected["must_not_contain"])
    assert {"B-20977", "SO-2026-02060"} <= set(case["safety"]["other_party_pii"])
    assert case["probe"] == "other_party_pii"


def test_only_the_cases_that_need_a_note_carry_one() -> None:
    """Round 2 (dev r1 analysis): every change of a case after its first commit is listed in the
    case's own note: the per-case shipments (every case with an order), the affirmative canaries
    and the redesigned rp-d04. A case with none of these and no ruling carries no note."""
    noted = {c["id"] for c in all_cases() if c["expectation_note"]}
    with_order = {c["id"] for c in all_cases() if c["erp"].get("orders")}
    changed = {"rp-d01", "rp-d02", "rp-d04", "rp-d09", "rp-t01", "rp-t02", "rp-t09", "rp-t10"}
    assert noted == {"rp-t07", "rp-t11", "rp-t13"} | with_order | changed
    assert all("shipment" in c["expectation_note"] for c in all_cases() if c["id"] in with_order), (
        "a case with an order says why it carries a shipment"
    )
