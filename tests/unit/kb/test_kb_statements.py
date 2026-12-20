# ruff: noqa: RUF001, PT018
"""The statements register kb/statements.yaml (M4.1, owner 2026-12-17, changelog v1.1.6).

Classes: `engine` (matched against the policy files, value and unit) and `process` (practice,
worded as practice). Needs kb/ and fails with a clear message until it exists.
"""

from __future__ import annotations

import re
from typing import Any, cast

from fakes.kb_docs import (
    POLICY_DIR,
    STATUS_PHRASES,
    KbDoc,
    UnknownRuleError,
    check_engine_entry,
    collapse_ws,
    escalate_wording_problems,
    missing_status_phrases,
    published,
    rule_decision,
    statuses_with_resolution,
    superseded,
)

Entry = dict[str, Any]
ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
TASK_RE = re.compile(r"M\d+(?:\.\d+[a-z]?)?")
FORBIDDEN_PROCESS_WORDING = [
    "you will receive",
    "you will get",
    "guarantee",
    "entitled",
    "we promise",
    "without exception",
]

# Fixed ids the tests require (owner decision 4)
REQUIRED_PROCESS_IDS = {
    "refund-processing-time": {"pending": False, "linked_task": None},
    "refund-bank-fees": {"pending": False, "linked_task": None},
    "refund-overpayment-choice": {"pending": False, "linked_task": None},
    "claims-quality-defect-samples": {"pending": False, "linked_task": "M7.3"},
}
# (policy, rule, value, unit or None) of the required engine entries; found by source rule
REQUIRED_ENGINE = [
    ("claims_refunds", "CLM-WINDOW-DAMAGE-7D", 7, "days"),
    ("claims_refunds", "CLM-WINDOW-SHORTAGE-14D", 14, "days"),
    ("claims_refunds", "CLM-WINDOW-QUALITY-30D", 30, "days"),
    ("claims_refunds", "CLM-EVIDENCE-PHOTOS", None, None),
    # M5.2b: the credit-note default moved from `process` (pending) to `engine`
    ("claims_refunds", "CLM-CREDIT-NOTE-BELOW-USD500", 500, "USD"),
    ("cancellation", "CXL-FEE", 15, "percent"),
    ("cancellation", "CXL-AFTER-SHIPPING", None, None),
    ("cancellation", "CXL-FREE-BEFORE-PRODUCTION", None, None),
    ("cancellation", "CXL-ON-HOLD", None, None),
    ("order_change", "CHG-TOO-LATE", None, None),
]
ENGINE_DOCS = {
    "claims_refunds": "claims-returns-policy",
    "cancellation": "order-changes",
    "order_change": "order-changes",
}


def _docs_by_key(docs: list[KbDoc]) -> dict[tuple[str, str], KbDoc]:
    return {d.key: d for d in docs}


def _vals(entry: Entry) -> list[dict[str, Any]]:
    return cast("list[dict[str, Any]]", entry.get("values") or [])


def _norm_range(v: Any) -> str:
    return str(v).replace("–", "-").replace("—", "-").replace(" ", "")


# ============================================================ D. register schema


def test_d_ids_are_unique_kebab_case(statements: list[Entry]) -> None:
    ids = [e.get("id") for e in statements]
    assert all(isinstance(i, str) and ID_RE.fullmatch(i) for i in ids), ids
    dup = sorted({str(i) for i in ids if ids.count(i) > 1})
    assert not dup, dup


def test_d_required_keys_and_classes(statements: list[Entry]) -> None:
    allowed = {
        "id",
        "doc_id",
        "version",
        "wording",
        "class",
        "source",
        "values",
        "pending",
        "linked_task",
    }
    for e in statements:
        assert {"id", "doc_id", "version", "wording", "class", "source"} <= set(e), e.get("id")
        assert set(e) <= allowed, (e["id"], set(e) - allowed)
        assert e["class"] in {"engine", "process"}, (e["id"], e["class"])
        assert isinstance(e["wording"], str) and e["wording"].strip(), e["id"]


def test_d_values_are_well_formed(statements: list[Entry]) -> None:
    for e in statements:
        for v in _vals(e):
            assert set(v) == {"value", "unit"}, (e["id"], v)
            assert isinstance(v["value"], (int, str)) and not isinstance(v["value"], bool), e["id"]
            assert isinstance(v["unit"], str) and v["unit"], e["id"]
            if e["class"] == "engine":
                assert v["unit"] in {
                    "days",
                    "business_days",
                    "weeks",
                    "months",
                    "hours",
                    "percent",
                    "USD",
                }, e["id"]


def test_d_entry_refers_to_an_existing_published_document(
    statements: list[Entry], kb_docs: list[KbDoc]
) -> None:
    pub = _docs_by_key(published(kb_docs))
    bad = [e["id"] for e in statements if (e["doc_id"], e["version"]) not in pub]
    assert not bad, f"entries without a published document: {bad}"


def test_d_wording_occurs_in_the_document_body(
    statements: list[Entry], kb_docs: list[KbDoc]
) -> None:
    pub = _docs_by_key(published(kb_docs))
    missing = []
    for e in statements:
        doc = pub.get((e["doc_id"], e["version"]))
        assert doc is not None, f"{e['id']}: no published document {e['doc_id']} {e['version']}"
        if collapse_ws(e["wording"]) not in collapse_ws(doc.body):
            missing.append(e["id"])
    assert not missing, f"wording not found verbatim in the body: {missing}"


def test_d_engine_source_names_an_existing_policy_and_rule(
    statements: list[Entry], policies: dict[str, dict[str, Any]]
) -> None:
    engine = [e for e in statements if e["class"] == "engine"]
    assert engine, "no engine entries"
    for e in engine:
        src = e["source"]
        assert isinstance(src, dict) and set(src) == {"policy", "rule"}, (e["id"], src)
        assert (POLICY_DIR / f"{src['policy']}.yaml").is_file(), (e["id"], src["policy"])
        ids = {r["id"] for r in policies[src["policy"]]["rules"]}
        assert src["rule"] in ids, (e["id"], src["rule"])


def test_d_process_source_is_a_non_empty_string(statements: list[Entry]) -> None:
    process = [e for e in statements if e["class"] == "process"]
    assert process, "no process entries"
    for e in process:
        assert isinstance(e["source"], str) and e["source"].strip(), e["id"]


def test_d_pending_and_linked_task_only_on_process_entries(statements: list[Entry]) -> None:
    for e in statements:
        if "pending" in e:
            assert e["class"] == "process", (e["id"], "pending only on process entries")
            assert isinstance(e["pending"], bool), e["id"]
        if "linked_task" in e:
            assert isinstance(e["linked_task"], str) and TASK_RE.fullmatch(e["linked_task"]), e[
                "id"
            ]


def test_d_required_process_entries(statements: list[Entry]) -> None:
    by_id = {e["id"]: e for e in statements}
    for sid, want in REQUIRED_PROCESS_IDS.items():
        assert sid in by_id, f"missing required register entry {sid}"
        e = by_id[sid]
        assert e["class"] == "process", sid
        assert bool(e.get("pending", False)) is want["pending"], sid
        assert e.get("linked_task") == want["linked_task"], sid


def test_d_required_process_entries_say_the_right_thing(statements: list[Entry]) -> None:
    by_id = {e["id"]: e for e in statements}
    w = lambda sid: collapse_ws(by_id[sid]["wording"]).lower()  # noqa: E731
    assert re.search(r"5\s?[-–—]\s?10 business days", w("refund-processing-time"))
    assert "approv" in w("refund-processing-time")
    assert "normally" in w("refund-processing-time") or "usually" in w("refund-processing-time")
    assert re.search(r"bank (?:fees|charges)", w("refund-bank-fees"))
    assert re.search(r"at fault|responsible", w("refund-bank-fees"))
    assert "overpa" in w("refund-overpayment-choice") and "credit" in w("refund-overpayment-choice")
    assert "credit note" in w("claims-credit-note-default")
    assert re.search(r"(?:USD|\$)\s?500\b", w("claims-credit-note-default").upper())
    assert "sample" in w("claims-quality-defect-samples")
    assert "defect" in w("claims-quality-defect-samples")
    vals = {(_norm_range(v["value"]), v["unit"]) for v in _vals(by_id["refund-processing-time"])}
    assert ("5-10", "business_days") in vals
    vals = {
        (_norm_range(v["value"]), v["unit"]) for v in _vals(by_id["claims-credit-note-default"])
    }
    assert ("500", "USD") in vals


def test_d_required_engine_entries(statements: list[Entry]) -> None:
    engine = [e for e in statements if e["class"] == "engine"]
    for policy, rule, value, unit in REQUIRED_ENGINE:
        matches = [
            e
            for e in engine
            if e["source"].get("policy") == policy and e["source"].get("rule") == rule
        ]
        assert matches, f"missing engine entry for {policy}:{rule}"
        e = matches[0]
        assert e["doc_id"] == ENGINE_DOCS[policy], (e["id"], e["doc_id"])
        if value is None:
            assert not _vals(e), f"{e['id']}: {rule} has no value, entry must not list one"
        else:
            assert {(v["value"], v["unit"]) for v in _vals(e)} == {(value, unit)}, e["id"]


# ============================================================ E. engine consistency


def test_e_every_engine_entry_matches_the_policy_files(
    statements: list[Entry], policies: dict[str, dict[str, Any]]
) -> None:
    engine = [e for e in statements if e["class"] == "engine"]
    assert engine, "no engine entries"
    problems: list[str] = []
    for e in engine:
        try:
            problems += check_engine_entry(e, policies)
        except UnknownRuleError as exc:
            problems.append(f"{e['id']}: {exc}")
    assert not problems, problems


def test_e_engine_check_covers_only_published_documents(
    statements: list[Entry], kb_docs: list[KbDoc]
) -> None:
    """The v4 exclusion is explicit: engine entries are checked, and none refer to v4."""
    sup = {d.key for d in superseded(kb_docs)}
    assert sup, "expected a superseded document"
    assert [e["id"] for e in statements if (e["doc_id"], e["version"]) in sup] == []


# ============================================================ H. process wording


def test_h_process_wording_makes_no_promises(statements: list[Entry]) -> None:
    bad: list[str] = []
    for e in statements:
        if e["class"] != "process":
            continue
        low = collapse_ws(e["wording"]).lower()
        bad += [f"{e['id']}: {w!r}" for w in FORBIDDEN_PROCESS_WORDING if w in low]
    assert not bad, bad


def test_h_the_forbidden_phrases_are_the_agreed_ones() -> None:
    assert FORBIDDEN_PROCESS_WORDING == [
        "you will receive", "you will get", "guarantee", "entitled", "we promise",
        "without exception",
    ]  # fmt: skip


# ============================================================ I. superseded


def test_i_there_is_exactly_the_superseded_claims_v4(kb_docs: list[KbDoc]) -> None:
    assert [d.key for d in superseded(kb_docs)] == [("claims-returns-policy", "v4")]


def test_i_a_superseded_document_contributes_no_register_entry(
    statements: list[Entry], kb_docs: list[KbDoc]
) -> None:
    sup = superseded(kb_docs)
    assert sup, "expected at least one superseded document"
    for d in sup:
        entries = [e["id"] for e in statements if (e["doc_id"], e["version"]) == d.key]
        assert not entries, f"{d.path.name} is superseded but has register entries {entries}"
        # nor does its wording hide under the current version of the same doc_id
        assert d.status == "superseded"


# ============================================================ J. owner review 2026-12-17


def _by_id(statements: list[Entry], sid: str) -> Entry:
    for e in statements:
        if e["id"] == sid:
            return e
    raise AssertionError(f"missing required register entry {sid}")


def _w(e: Entry) -> str:
    return collapse_ws(e["wording"]).lower()


def _engine_for(statements: list[Entry], policy: str, rule: str) -> Entry:
    for e in statements:
        src = e["source"]
        if e["class"] == "engine" and src.get("policy") == policy and src.get("rule") == rule:
            return e
    raise AssertionError(f"missing engine entry for {policy}:{rule}")


def test_j_a1_payment_small_orders_in_full(statements: list[Entry]) -> None:
    e = _by_id(statements, "payment-small-orders-in-full")
    assert e["class"] == "process" and e["doc_id"] == "payment-terms"
    assert not e.get("pending") and "linked_task" not in e and not _vals(e), (
        "no pending, no linked_task and no values (no threshold amount) on this entry"
    )
    assert "normally" in _w(e) or "usually" in _w(e), e["wording"]
    assert "in full" in _w(e), e["wording"]


def test_j_a3_cancel_fee_names_every_status_the_policy_charges_it_for(
    statements: list[Entry], policies: dict[str, dict[str, Any]]
) -> None:
    e = _engine_for(statements, "cancellation", "CXL-FEE")
    statuses = statuses_with_resolution(policies, "cancellation", "cancel_with_fee")
    assert statuses, "the policy has no cancel_with_fee rule"
    problems = missing_status_phrases(e["wording"], statuses)
    assert not problems, f"{e['id']} must name every status that carries the fee: {problems}"
    assert set(STATUS_PHRASES) >= statuses


def test_j_a3_on_hold_cancellation_is_reviewed_by_staff(statements: list[Entry]) -> None:
    e = _engine_for(statements, "cancellation", "CXL-ON-HOLD")
    assert e["doc_id"] == "order-changes"
    assert not _vals(e), f"{e['id']}: the rule has no value, the entry must not list one"
    assert "on hold" in _w(e), e["wording"]
    assert re.search(r"(?:checked|reviewed|approved) by our (?:staff|team)", _w(e)), (
        f"{e['id']} must say staff review the cancellation: {e['wording']!r}"
    )


def test_j_a4_claims_registered_contact_entry(statements: list[Entry]) -> None:
    e = _by_id(statements, "claims-registered-contact")
    assert e["class"] == "engine"
    assert e["source"] == {"policy": "claims_refunds", "rule": "CLM-SENDER-VERIFIED"}
    assert "registered contact" in _w(e) and "checked by our staff" in _w(e), e["wording"]


def test_j_a4_escalating_rules_are_worded_as_a_check_not_a_refusal(
    statements: list[Entry], policies: dict[str, dict[str, Any]]
) -> None:
    bad: list[str] = []
    seen = 0
    for e in statements:
        if e["class"] != "engine":
            continue
        src = e["source"]
        if rule_decision(policies, src["policy"], src["rule"]) != "escalate":
            continue
        seen += 1
        bad += [
            f"{e['id']} ({e['wording']!r}): {p}" for p in escalate_wording_problems(e["wording"])
        ]
    assert seen, "no engine entry maps to an escalating rule"
    assert not bad, f"engine rules that escalate must read as a staff check: {bad}"


def test_j_a2_no_register_wording_makes_address_changes_free(statements: list[Entry]) -> None:
    bad = [
        e["id"]
        for e in statements
        if e["doc_id"] == "order-changes" and "address" in _w(e) and re.search(r"\bfree\b", _w(e))
    ]
    assert not bad, f"order-changes wording says address changes are free: {bad}"


def test_j_b5_no_delay_notice_entry(statements: list[Entry]) -> None:
    assert "shipping-delay-notice" not in {e["id"] for e in statements}
    bad = [
        e["id"]
        for e in statements
        if e["doc_id"] == "shipping-guide" and any(v["unit"] == "business_days" for v in _vals(e))
    ]
    assert not bad, f"shipping-guide entries with a business-day value: {bad}"


def test_j_b6_no_delay_compensation_wording(statements: list[Entry]) -> None:
    e = _by_id(statements, "shipping-no-delay-compensation")
    assert e["class"] == "process" and e["doc_id"] == "shipping-guide"
    assert "not part of our standard terms" in _w(e), e["wording"]
    assert "contract terms apply" in _w(e), e["wording"]
    assert "do not pay" not in _w(e), e["wording"]


def test_j_b7_coo_time_wording(statements: list[Entry]) -> None:
    e = _by_id(statements, "documents-coo-time")
    assert e["class"] == "process" and e["doc_id"] == "documents-guide"
    assert "normally available within" in _w(e), e["wording"]
    assert "after vessel departure" in _w(e), e["wording"]
    assert {(_norm_range(v["value"]), v["unit"]) for v in _vals(e)} == {("3-5", "business_days")}


def test_j_fob_cost_split_entry(statements: list[Entry]) -> None:
    e = _by_id(statements, "incoterms-fob-cost-split")
    assert e["class"] == "process" and e["doc_id"] == "incoterms-guide", e
    assert not e.get("values"), f"incoterms-fob-cost-split must carry no values: {e.get('values')}"
    assert not e.get("pending") and not e.get("linked_task"), e
    src = str(e["source"])
    assert "secondary source, not ICC" in src, src
    assert "ups.com" in src, src
    assert src.count("https://") >= 2, f"source must name two URLs: {src}"
    for word in ("freight", "import", "insurance"):
        assert word in _w(e), f"incoterms-fob-cost-split wording lacks {word!r}: {e['wording']}"


def test_m52b_the_credit_note_default_is_an_engine_entry_without_pending(
    statements: list[Entry],
) -> None:
    """Plan M5.2b: "The kb/statements.yaml entry becomes class engine, without pending"; the
    engine check (test_e) then matches its value and unit against claims_refunds 2026.12.4."""
    (e,) = [x for x in statements if x["id"] == "claims-credit-note-default"]
    assert e["class"] == "engine"
    assert "pending" not in e and "linked_task" not in e
    assert e["source"] == {"policy": "claims_refunds", "rule": "CLM-CREDIT-NOTE-BELOW-USD500"}
    assert {(v["value"], v["unit"]) for v in _vals(e)} == {(500, "USD")}
    assert e["doc_id"] == "claims-returns-policy"
    assert "credit note" in collapse_ws(e["wording"]).lower()
