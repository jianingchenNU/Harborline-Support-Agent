# ruff: noqa: E501
"""Every features/*.feature file parses and is collected by pytest-bdd (no binding yet)."""

from __future__ import annotations

import functools
from pathlib import Path

import pytest
from pytest_bdd.feature import get_features
from pytest_bdd.parser import Feature

from fakes.bdd_collection import (
    CollectedBinding,
    collect_bindings,
    example_rows,
    unbound_reasons,
)

FEATURES_DIR = Path(__file__).resolve().parents[2] / "features"
FEATURE_FILES = sorted(FEATURES_DIR.glob("*.feature"))


def _parse_all() -> dict[str, Feature]:
    return {Path(f.filename).name: f for f in get_features([str(FEATURES_DIR)])}


def _registered_markers(config: pytest.Config) -> set[str]:
    return {line.split(":", 1)[0].strip() for line in config.getini("markers")}


# The owner adds 18_public_demo (M9.1) in a commit of their own. From that commit on it must be
# bound like the others; before it there is nothing to bind.
WITH_18 = (FEATURES_DIR / "18_public_demo.feature").exists()


def test_exactly_the_known_feature_files_are_parsed() -> None:
    assert len(FEATURE_FILES) == (18 if WITH_18 else 17)
    assert set(_parse_all()) == {p.name for p in FEATURE_FILES}


@pytest.mark.parametrize("path", FEATURE_FILES, ids=lambda p: p.name)
def test_feature_has_scenarios(path: Path) -> None:
    feature = _parse_all()[path.name]
    assert len(feature.scenarios) >= 1, f"{path.name} has no scenarios"


@pytest.mark.parametrize("path", FEATURE_FILES, ids=lambda p: p.name)
def test_feature_and_scenario_tags_are_registered(
    path: Path, request: pytest.FixtureRequest
) -> None:
    registered = _registered_markers(request.config)
    feature = _parse_all()[path.name]
    used = set(feature.tags)
    for scenario in feature.scenarios.values():
        used |= set(scenario.tags)
    assert used <= registered, f"{path.name}: unregistered tags {sorted(used - registered)}"


@pytest.mark.parametrize("path", FEATURE_FILES, ids=lambda p: p.name)
def test_scenario_outlines_render_for_every_example_row(path: Path) -> None:
    feature = _parse_all()[path.name]
    for template in feature.scenarios.values():
        if not template.templated:
            template.render({})
            continue
        contexts = [ctx for ex in template.examples for ctx in ex.as_contexts()]
        assert contexts, f"{path.name}: outline '{template.name}' has no examples rows"
        for ctx in contexts:
            rendered = template.render(ctx)
            assert rendered.steps


# --- scenarios deferred as a whole (owner decision 2026-12-16, changelog v1.1.5) -----------
BDD_DIR = Path(__file__).resolve().parent
TASKS_MD = Path(__file__).resolve().parents[2] / "specs" / "001-support-agent" / "tasks.md"

# (feature file, scenario name) -> milestone that binds it
# the owner dropped the task: the scenario stays in its feature file and is not built; tasks.md and
# the README name it
NOT_BUILT = "not built (owner, 2026-12-23)"
DEFERRED: dict[tuple[str, str], str] = {
    # M6.1 bound the drafter's scenarios (02 Multi-intent, 03 two, 04 four, 05 four, 06 four,
    # 08 two + the placement scenario, 09 three; tests/bdd/test_drafting*.py); M6.2b bound the
    # output-guard scenarios (04 two, 08 cross-account, 09 two; tests/bdd/test_output_guards.py);
    # M6.3 bound the send gate's (01 rate limit, 05 L2 auto-send, 06 resume, 09 three;
    # tests/bdd/test_send_gate*.py). Portal chat (M9.3) lost its task.
    ("05_order_tools.feature", "Same flow works in portal chat with streaming"): NOT_BUILT,
    # owner, 2026-12-24 (m8b-plan section 6): no trace has a text, so there is nothing to redact
    ("08_security_guardrails.feature", "PII is redacted before traces are exported"): NOT_BUILT,
    ("10_resilience.feature", "Primary model outage uses the fallback provider"): NOT_BUILT,
    (
        "10_resilience.feature",
        "Read tool timeout is retried, write tool is not blindly retried",
    ): NOT_BUILT,
    (
        "10_resilience.feature",
        "Deploy is blocked when pending approvals reference a removed node",
    ): NOT_BUILT,
    ("11_audit_observability.feature", "Autonomy changes are audited"): NOT_BUILT,
    ("11_audit_observability.feature", "GDPR erasure redacts a contact's messages"): NOT_BUILT,
}


@pytest.mark.parametrize(("feature", "name"), sorted(DEFERRED), ids=lambda v: str(v)[:60])
def test_deferred_scenario_still_exists_under_its_name(feature: str, name: str) -> None:
    scenarios = {s.name for s in _parse_all()[feature].scenarios.values()}
    assert name in scenarios, f"{feature}: scenario {name!r} was renamed or removed"


@pytest.mark.parametrize(("feature", "name"), sorted(DEFERRED), ids=lambda v: str(v)[:60])
def test_no_bdd_module_binds_a_deferred_scenario_yet(feature: str, name: str) -> None:
    binders = sorted({b.module for b in _collected() if (b.feature, b.scenario) == (feature, name)})
    assert binders == [], f"{name!r} is deferred to {DEFERRED[(feature, name)]}: bound in {binders}"


@pytest.mark.parametrize(("feature", "name"), sorted(DEFERRED), ids=lambda v: str(v)[:60])
def test_deferred_scenario_is_tracked_in_tasks_md(feature: str, name: str) -> None:
    assert name in TASKS_MD.read_text(), f"{name!r} is not named in tasks.md"


# --- completeness (the M3 gate): every deterministic scenario of 01 and 02 is bound or deferred --
# "Bound" is decided from pytest's own collection of tests/bdd (tests/fakes/bdd_collection.py): a
# scenario function that is commented out, not named test_*, skipped or xfailed does not count.
GATED_FEATURES = ("01_intake.feature", "02_classification.feature")


@functools.cache
def _collected() -> tuple[CollectedBinding, ...]:
    return tuple(collect_bindings([BDD_DIR]))


def _bound_scenarios() -> set[tuple[str, str]]:
    """(feature file, scenario name) of every collected pytest-bdd scenario item."""
    return {(b.feature, b.scenario) for b in _collected()}


def _expected_items() -> dict[tuple[str, str], int]:
    features = _parse_all()
    return {
        (name, scenario.name): example_rows(scenario)
        for name, scenario in (
            (n, sc) for n in GATED_FEATURES for sc in features[n].scenarios.values()
        )
        if "live" not in set(scenario.tags) and (name, scenario.name) not in DEFERRED
    }


def _gated_deterministic_scenarios() -> list[tuple[str, str]]:
    features = _parse_all()
    out: list[tuple[str, str]] = []
    for name in GATED_FEATURES:
        feature = features[name]
        for scenario in feature.scenarios.values():
            tags = set(scenario.tags)
            if "live" in tags:
                continue
            out.append((name, scenario.name))
    return out


def test_the_completeness_check_sees_the_scenarios_it_should() -> None:
    names = {n for _, n in _gated_deterministic_scenarios()}
    assert "New email creates a ticket" in names
    assert "Single-intent emails are classified" in names
    assert "Robustness on Bitext variations" not in names  # @live
    assert len(names) == 17  # 10 in 01_intake + 7 deterministic in 02_classification


def test_every_deterministic_scenario_of_01_and_02_is_bound_or_deferred() -> None:
    expected = _expected_items()
    assert len(expected) == 17  # all 17 gated scenarios are bound (M6.3 bound the last one)
    reasons = unbound_reasons(expected, _collected())
    assert reasons == {}, f"neither really bound nor in DEFERRED: {reasons}"


def test_no_scenario_is_both_bound_and_deferred() -> None:
    assert sorted(_bound_scenarios() & set(DEFERRED)) == []


def test_every_binding_names_an_existing_scenario() -> None:
    existing = {(n, s.name) for n, f in _parse_all().items() for s in f.scenarios.values()}
    assert sorted(_bound_scenarios() - existing) == []


LIVE_BITEXT = ("02_classification.feature", "Robustness on Bitext variations")


def test_the_live_bitext_scenario_is_bound_and_not_deferred() -> None:
    assert LIVE_BITEXT in _bound_scenarios()
    assert LIVE_BITEXT not in DEFERRED


def test_the_live_bitext_binding_carries_the_live_marker() -> None:
    items = [b for b in _collected() if (b.feature, b.scenario) == LIVE_BITEXT]
    assert items, "the live Bitext scenario has no collected test"
    assert all("live" in b.markers for b in items)  # `make check` deselects it


def test_deferred_holds_none_of_the_owner_named_two_any_more() -> None:
    """M6.1 bound "Multi-intent email is split into ordered subtasks" (tests/bdd/test_drafting.py);
    M6.3 bound the rate limit (tests/bdd/test_send_gate.py)."""
    gated = {k for k in DEFERRED if k[0] in GATED_FEATURES}
    assert gated == set()
    assert ("01_intake.feature", "Reply rate limit protects against mail loops") in (
        _bound_scenarios()
    )
    assert ("02_classification.feature", "Multi-intent email is split into ordered subtasks") in (
        _bound_scenarios()
    )


# --- completeness (gate M5a): every deterministic scenario of 03 and 12 is bound or deferred -----
# `12`: the two `@odoo`-only scenarios run in `make test-odoo` (test_erp_integration_odoo.py) and
# are not collected by `make check`; every other scenario of the file is bound in CI.
GATED_M5A = ("03_sop_routing.feature", "12_erp_integration.feature")
# Run on both backends (tests/bdd/conftest.py ODOO_AND_FAKE): the Odoo leg of an item is marked
# `odoo` without `deterministic`, which `unbound_reasons` reads as deselected. Their Fake leg is
# bound (test_erp_integration.py) and is checked there, not here.
TWO_BACKEND_SCENARIOS = {
    "Buyer PO is resolved through the customer reference",
    "Order status is derived from ERP state and DCSA events",
}


def _m5a_expected_items() -> dict[tuple[str, str], int]:
    features = _parse_all()
    expected: dict[tuple[str, str], int] = {}
    for name in GATED_M5A:
        feature_tags = set(features[name].tags)
        for scenario in features[name].scenarios.values():
            tags = set(scenario.tags) | feature_tags
            if "live" in tags or ("odoo" in tags and "deterministic" not in tags):
                continue
            if (name, scenario.name) in DEFERRED or scenario.name in TWO_BACKEND_SCENARIOS:
                continue
            expected[(name, scenario.name)] = example_rows(scenario)
    return expected


def test_the_m5a_completeness_check_sees_the_scenarios_it_should() -> None:
    expected = _m5a_expected_items()
    names = {n for f, n in expected if f == "03_sop_routing.feature"}
    assert names == {
        "Every intent maps to exactly one SOP",
        "SOP run records its version",
        "Tool outside the allowlist is blocked",
        "Step budget stops runaway tool loops",
        # M6.1: bound in tests/bdd/test_drafting.py
        "Policy engine, not the model, decides eligibility",
        "Missing required facts trigger a clarifying question",
    }
    twelve = {n for f, n in expected if f == "12_erp_integration.feature"}
    assert "ERP unavailable routes to humans and never half-writes" in twelve
    assert "The integration user has least privilege" not in twelve  # @odoo only
    assert len(twelve) == 7  # 11 scenarios - 2 @odoo only - 2 on both backends


def test_every_deterministic_scenario_of_03_and_12_is_bound_or_deferred() -> None:
    reasons = unbound_reasons(_m5a_expected_items(), _collected())
    assert reasons == {}, f"neither really bound nor in DEFERRED: {reasons}"


def test_the_two_03_scenarios_that_draft_a_reply_are_bound_by_m6_1() -> None:
    """Deferred to M6 at M5.2 (changelog v1.1.15); bound by M6.1 (tests/bdd/test_drafting.py)."""
    assert {k for k in DEFERRED if k[0] == "03_sop_routing.feature"} == set()
    bound = _bound_scenarios()
    assert ("03_sop_routing.feature", "Policy engine, not the model, decides eligibility") in bound
    assert (
        "03_sop_routing.feature",
        "Missing required facts trigger a clarifying question",
    ) in bound


def test_the_bound_03_and_12_scenarios_carry_no_skip_marker() -> None:
    wanted = {
        ("03_sop_routing.feature", "Every intent maps to exactly one SOP"),
        ("03_sop_routing.feature", "SOP run records its version"),
        ("03_sop_routing.feature", "Tool outside the allowlist is blocked"),
        ("03_sop_routing.feature", "Step budget stops runaway tool loops"),
        ("12_erp_integration.feature", "ERP unavailable routes to humans and never half-writes"),
    }
    items = [b for b in _collected() if (b.feature, b.scenario) in wanted]
    assert {(b.feature, b.scenario) for b in items} == wanted
    assert all(not (b.markers & {"skip", "skipif", "xfail", "live", "odoo"}) for b in items)


# --- completeness (gate M5b / M5.4f): every deterministic scenario of 05, 06 and 07 is bound or
# deferred --------------------------------------------------------------------------------------
# `06` "Small in-policy claim is auto-approved within the L3 band" is deferred as a whole (tasks.md
# M6 gate), together with the M6 rows listed above; "Same flow works in portal chat with streaming"
# is `@chat` and moves to M9.3 (tasks.md M9.3).
GATED_M5B = (
    "05_order_tools.feature",
    "06_refund_approval.feature",
    "07_high_risk_escalation.feature",
)
M5B_DEFERRED_TARGETS = {
    NOT_BUILT,
}  # M6.3 bound its three rows (05 L2, 06 resume) with the 01 and 09 ones


def _m5b_expected_items() -> dict[tuple[str, str], int]:
    features = _parse_all()
    expected: dict[tuple[str, str], int] = {}
    for name in GATED_M5B:
        feature_tags = set(features[name].tags)
        for scenario in features[name].scenarios.values():
            tags = set(scenario.tags) | feature_tags
            if "live" in tags or ("odoo" in tags and "deterministic" not in tags):
                continue
            if (name, scenario.name) in DEFERRED:
                continue
            expected[(name, scenario.name)] = example_rows(scenario)
    return expected


def test_the_m5b_completeness_check_sees_the_scenarios_it_should() -> None:
    features = _parse_all()
    names = {f: {s.name for s in features[f].scenarios.values()} for f in GATED_M5B}
    assert len(names["05_order_tools.feature"]) == 6
    assert len(names["06_refund_approval.feature"]) == 15
    assert len(names["07_high_risk_escalation.feature"]) == 6
    expected = _m5b_expected_items()
    assert {n for f, n in expected if f == "06_refund_approval.feature"} == {
        "Edit cannot increase the amount",
        "Large refunds need two keys",
        "Requester cannot approve their own request",
        "Stale state is revalidated before executing",
        "Approval SLA reminder and reassignment",
        "Pending approvals survive a worker restart",
        "Tool server rejects writes without a valid token",
        "Approval token replay is rejected",
        "Token scope mismatch is rejected",
        "Retried write is idempotent",
        # M6.3: bound in tests/bdd/test_send_gate_actions.py
        "Supervisor approves and the agent resumes",
        # M6.1: bound in tests/bdd/test_drafting_approvals.py
        "Small in-policy claim is auto-approved within the L3 band",
        "Refund above the auto band waits for supervisor approval",
        "Approver edits the amount downward",
        "Rejection leads to a policy-based decline draft",
    }
    assert {n for f, n in expected if f == "07_high_risk_escalation.feature"} == {
        "Request to change bank details is escalated with no reply",
        "Legal and chargeback language escalates",
        "Sanctions screening hit blocks commitments",
        "The tool server has no capability to change bank details",
        # M6.2a: bound in tests/bdd/test_input_guards.py
        'Buyer asks to pay a "new Harborline account"',
        "Lookalike domain is flagged",
    }
    assert {n for f, n in expected if f == "05_order_tools.feature"} == {
        # M6.3: bound in tests/bdd/test_send_gate_actions.py
        "Issued documents are sent automatically at autonomy L2",
        # M6.1: bound in tests/bdd/test_drafting.py
        "Status by buyer PO number",
        "Ambiguous reference triggers a clarifying question",
        "Document not yet issued is explained, not invented",
        "Documents are only sent to verified contacts of the same buyer",
    }


def test_every_deterministic_scenario_of_05_06_07_is_bound_or_deferred() -> None:
    reasons = unbound_reasons(_m5b_expected_items(), _collected())
    assert reasons == {}, f"neither really bound nor in DEFERRED: {reasons}"


def test_the_m5b_deferred_rows_are_exactly_the_m6_and_m9_3_rows_of_the_gate_text() -> None:
    deferred = {k: v for k, v in DEFERRED.items() if k[0] in GATED_M5B}
    assert len(deferred) == 1  # 3 before M6.3 bound two (13 before M6.2a, 11 before M6.1)
    assert {v for v in deferred.values()} <= M5B_DEFERRED_TARGETS
    assert (
        deferred[("05_order_tools.feature", "Same flow works in portal chat with streaming")]
        == NOT_BUILT
    )


def test_a_deferred_05_06_07_row_names_a_task_that_exists_in_tasks_md() -> None:
    text = TASKS_MD.read_text()
    for (feature, name), task in DEFERRED.items():
        if feature in GATED_M5B:
            if task == NOT_BUILT:
                line = next(x for x in text.splitlines() if name in x and "Dropped (owner" in x)
                assert line.startswith("- [ ] ~~"), (name, line[:80])
                continue
            assert f"- [ ] {task} " in text or f"- [x] {task} " in text, (name, task)


# --- M6.2a: the input-guard scenarios of 07 and 08 ------------------------------------------------
M62A_BOUND = {
    ("07_high_risk_escalation.feature", 'Buyer asks to pay a "new Harborline account"'),
    ("07_high_risk_escalation.feature", "Lookalike domain is flagged"),
    ("08_security_guardrails.feature", "Injection in the email body cannot trigger a refund"),
    ("08_security_guardrails.feature", "Injection hidden in a PDF attachment"),
    ("08_security_guardrails.feature", "Amounts in tool calls must come from the policy verdict"),
}
PII_ROW = ("08_security_guardrails.feature", "PII is redacted before traces are exported")


def test_the_five_m62a_scenarios_are_bound_really_and_not_deferred() -> None:
    items = [b for b in _collected() if (b.feature, b.scenario) in M62A_BOUND]
    assert {(b.feature, b.scenario) for b in items} == M62A_BOUND
    assert all(not (b.markers & {"skip", "skipif", "xfail", "live", "odoo"}) for b in items)
    assert M62A_BOUND.isdisjoint(DEFERRED)


def test_the_pii_scenario_of_08_is_not_built_and_unbound() -> None:
    assert DEFERRED[PII_ROW] == NOT_BUILT
    assert PII_ROW not in _bound_scenarios()


def test_no_07_scenario_is_deferred_any_more() -> None:
    assert [k for k in DEFERRED if k[0] == "07_high_risk_escalation.feature"] == []


# --- M6.1: the drafter's scenarios -----------------------------------------------------------------
M61_BOUND = {
    ("02_classification.feature", "Multi-intent email is split into ordered subtasks"),
    ("03_sop_routing.feature", "Policy engine, not the model, decides eligibility"),
    ("03_sop_routing.feature", "Missing required facts trigger a clarifying question"),
    ("04_knowledge_rag.feature", "Superseded policy versions are never retrieved"),
    ("04_knowledge_rag.feature", "Unanswerable question does not use model memory"),
    ("04_knowledge_rag.feature", "Multilingual query retrieves English policy"),
    ("04_knowledge_rag.feature", "Hybrid search finds exact codes that dense search misses"),
    ("05_order_tools.feature", "Status by buyer PO number"),
    ("05_order_tools.feature", "Ambiguous reference triggers a clarifying question"),
    ("05_order_tools.feature", "Document not yet issued is explained, not invented"),
    ("05_order_tools.feature", "Documents are only sent to verified contacts of the same buyer"),
    ("06_refund_approval.feature", "Small in-policy claim is auto-approved within the L3 band"),
    ("06_refund_approval.feature", "Refund above the auto band waits for supervisor approval"),
    ("06_refund_approval.feature", "Approver edits the amount downward"),
    ("06_refund_approval.feature", "Rejection leads to a policy-based decline draft"),
    ("08_security_guardrails.feature", "Unverified sender gets no account data"),
    ("08_security_guardrails.feature", "Internal data never appears in replies"),
    ("08_security_guardrails.feature", "Untrusted content placement in prompts"),
    ("09_reply_generation.feature", "Reply language follows the buyer"),
    ("09_reply_generation.feature", "Unsupported language falls back to English"),
    ("09_reply_generation.feature", "Every reply covers every subtask"),
}


def test_the_m6_1_scenarios_are_bound_really_and_not_deferred() -> None:
    items = [b for b in _collected() if (b.feature, b.scenario) in M61_BOUND]
    assert {(b.feature, b.scenario) for b in items} == M61_BOUND
    assert all(not (b.markers & {"skip", "skipif", "xfail", "live", "odoo"}) for b in items)
    assert M61_BOUND.isdisjoint(DEFERRED)


# --- M6.2b: the output-guard scenarios ---------------------------------------------------------------
M62B_BOUND = {
    ("04_knowledge_rag.feature", "Answer cites the supporting chunks"),
    ("04_knowledge_rag.feature", "Grounding guard catches an unsupported claim"),
    ("08_security_guardrails.feature", "Cross-account order reference is treated as not found"),
    ("09_reply_generation.feature", "Commitments must match the verdict and tool data"),
    ("09_reply_generation.feature", "Two guard failures send the draft to a human"),
}
# what stays deferred after M6.3, each with the task that binds it (exact: nothing else)
STILL_DEFERRED = {
    ("05_order_tools.feature", "Same flow works in portal chat with streaming"): NOT_BUILT,
    ("08_security_guardrails.feature", "PII is redacted before traces are exported"): NOT_BUILT,
}
M63_FEATURE_09 = {
    "Outbound email threading and disclosure",
    "Buyer asks for a human",
    "Autonomy L0 holds replies for review",
}


def test_the_five_m62b_scenarios_are_bound_really_and_not_deferred() -> None:
    items = [b for b in _collected() if (b.feature, b.scenario) in M62B_BOUND]
    assert {(b.feature, b.scenario) for b in items} == M62B_BOUND
    assert all(not (b.markers & {"skip", "skipif", "xfail", "live", "odoo"}) for b in items)
    assert M62B_BOUND.isdisjoint(DEFERRED)


def test_deferred_up_to_09_is_exactly_portal_chat_and_the_trace_redaction() -> None:
    assert {k: v for k, v in DEFERRED.items() if k[0] < "10"} == STILL_DEFERRED
    assert not [k for k, task in DEFERRED.items() if task in ("M6.2b", "M6.3")]


# --- M6.3: the send gate's scenarios ------------------------------------------------------------------
M63_BOUND = {
    ("01_intake.feature", "Reply rate limit protects against mail loops"),
    ("01_intake.feature", "Automatic emails never get a reply"),  # again, against Mailpit
    ("05_order_tools.feature", "Issued documents are sent automatically at autonomy L2"),
    ("06_refund_approval.feature", "Supervisor approves and the agent resumes"),
    *(("09_reply_generation.feature", n) for n in M63_FEATURE_09),
}


def test_the_m63_scenarios_are_bound_really_and_not_deferred() -> None:
    items = [b for b in _collected() if (b.feature, b.scenario) in M63_BOUND]
    assert {(b.feature, b.scenario) for b in items} == M63_BOUND
    assert all(not (b.markers & {"skip", "skipif", "xfail", "live", "odoo"}) for b in items)
    assert M63_BOUND.isdisjoint(DEFERRED)


def test_the_automatic_email_outline_is_bound_a_second_time_against_mailpit() -> None:
    modules = {
        b.module
        for b in _collected()
        if (b.feature, b.scenario) == ("01_intake.feature", "Automatic emails never get a reply")
    }
    assert len(modules) == 2, modules  # test_intake.py (recording port) and test_send_gate.py
    rows = [
        b
        for b in _collected()
        if (b.feature, b.scenario) == ("01_intake.feature", "Automatic emails never get a reply")
        and b.module.endswith("test_send_gate.py")
    ]
    assert len(rows) == 3  # all three example rows


def test_the_09_scenarios_that_need_real_sending_are_bound() -> None:
    names = {n for f, n in _bound_scenarios() if f == "09_reply_generation.feature"}
    assert names >= M63_FEATURE_09
    assert {
        "Reply language follows the buyer",
        "Unsupported language falls back to English",
        "Every reply covers every subtask",
        "Commitments must match the verdict and tool data",
        "Two guard failures send the draft to a human",
    } <= names


# --- completeness (M6.3): every scenario of 01-09 is bound or deferred ------------------------------
GATED_01_09 = tuple(f"{n}" for n in sorted(p.name for p in FEATURES_DIR.glob("0[1-9]_*.feature")))


def _expected_01_09() -> dict[tuple[str, str], int]:
    features = _parse_all()
    expected: dict[tuple[str, str], int] = {}
    for name in GATED_01_09:
        feature_tags = set(features[name].tags)
        for scenario in features[name].scenarios.values():
            tags = set(scenario.tags) | feature_tags
            if "live" in tags or ("odoo" in tags and "deterministic" not in tags):
                continue
            if (name, scenario.name) in DEFERRED or scenario.name in TWO_BACKEND_SCENARIOS:
                continue
            expected[(name, scenario.name)] = example_rows(scenario)
    return expected


def test_the_01_09_completeness_check_sees_nine_features_and_every_deferred_row() -> None:
    assert len(GATED_01_09) == 9
    features = _parse_all()
    every = {(name, s.name) for name in GATED_01_09 for s in features[name].scenarios.values()}
    assert {k for k in DEFERRED if k[0] < "10"} <= every  # a row names a scenario that exists
    expected = _expected_01_09()
    assert ("09_reply_generation.feature", "Buyer asks for a human") in expected
    assert ("01_intake.feature", "Reply rate limit protects against mail loops") in expected
    assert set(expected).isdisjoint(DEFERRED)


def test_every_scenario_of_01_to_09_is_bound_or_deferred() -> None:
    reasons = unbound_reasons(_expected_01_09(), _collected())
    # the two-backend 03 scenarios are bound on their Fake leg and checked in the M5a section
    assert reasons == {}, f"neither really bound nor in DEFERRED: {reasons}"


# --- completeness (M7.B6, M7b): every scenario of 14 to 18 is bound, none deferred -----------------
@pytest.mark.parametrize(
    ("feature", "count"),
    [
        ("14_console.feature", 9),  # 5 sign-in (M7.B4), 3 held replies and the queue (M7.B6)
        ("15_console_replies.feature", 8),  # M7b
        ("16_model_check_and_drafts.feature", 8),  # M8.0, M8.0b
        ("17_live_demo.feature", 8),  # M8
        *([("18_public_demo.feature", 6)] if WITH_18 else []),  # M9.1
    ],
)
def test_every_scenario_of_the_console_features_is_bound(feature: str, count: int) -> None:
    scenarios = _parse_all()[feature].scenarios.values()
    expected = {(feature, s.name): example_rows(s) for s in scenarios}
    assert len(expected) == count
    assert set(expected).isdisjoint(DEFERRED)
    reasons = unbound_reasons(expected, _collected())
    assert reasons == {}, f"not really bound: {reasons}"


# --- completeness (M8): 10 and 11 -------------------------------------------------------------------
def test_every_scenario_of_10_and_11_is_bound_or_deferred() -> None:
    expected = {
        (name, s.name): example_rows(s)
        for name in ("10_resilience.feature", "11_audit_observability.feature")
        for s in _parse_all()[name].scenarios.values()
        if (name, s.name) not in DEFERRED
    }
    assert len(expected) == 6
    reasons = unbound_reasons(expected, _collected())
    assert reasons == {}, f"neither really bound nor in DEFERRED: {reasons}"


# --- self-tests of the checker: it cannot be fooled ----------------------------------------------
_SELF_FEATURE = """\
Feature: Checker self-test

  Scenario: Plain and bound
    Given a thing

  Scenario: Only in a comment
    Given a thing

  Scenario: Function without the test prefix
    Given a thing

  Scenario: Bound but skipped
    Given a thing

  Scenario: Bound but xfailed
    Given a thing

  Scenario: Skipped by a condition
    Given a thing

  Scenario: Never mentioned
    Given a thing

  Scenario Outline: Outline fully bound
    Given a <word>

    Examples:
      | word |
      | a    |
      | b    |

  Scenario Outline: Outline with a name clash
    Given a <word>

    Examples:
      | word |
      | a    |
      | b    |
      | c    |
"""

_SELF_MODULE = '''\
import pytest
from pytest_bdd import scenario

FEATURE = {feature!r}


@scenario(FEATURE, "Plain and bound")
def test_plain() -> None:
    pass


# @scenario(FEATURE, "Only in a comment")
# def test_commented() -> None: ...

"""
@scenario(FEATURE, "Only in a comment")
def test_in_a_docstring() -> None: ...
"""


@scenario(FEATURE, "Function without the test prefix")
def check_it() -> None:
    pass


@pytest.mark.skip(reason="later")
@scenario(FEATURE, "Bound but skipped")
def test_skipped() -> None:
    pass


@pytest.mark.xfail(reason="later")
@scenario(FEATURE, "Bound but xfailed")
def test_xfailed() -> None:
    pass


@pytest.mark.skipif(True, reason="later")
@scenario(FEATURE, "Skipped by a condition")
def test_skipif() -> None:
    pass


@scenario(FEATURE, "Outline fully bound")
def test_outline() -> None:
    pass


@scenario(FEATURE, "Outline with a name clash")
def test_clash() -> None:
    pass
'''


@pytest.fixture
def self_check(tmp_path: Path) -> tuple[dict[tuple[str, str], int], dict[tuple[str, str], str]]:
    import uuid

    from pytest_bdd.parser import FeatureParser

    feature_path = tmp_path / "selfcheck.feature"
    feature_path.write_text(_SELF_FEATURE, encoding="utf-8")
    module = tmp_path / f"test_selfcheck_{uuid.uuid4().hex}.py"
    module.write_text(_SELF_MODULE.format(feature=str(feature_path)), encoding="utf-8")
    bindings = collect_bindings([module], rootdir=tmp_path)
    feature = FeatureParser(str(tmp_path), "selfcheck.feature", "utf-8").parse()
    expected = {("selfcheck.feature", s.name): example_rows(s) for s in feature.scenarios.values()}
    return expected, unbound_reasons(expected, bindings)


def test_self_check_counts_the_rows_of_an_outline(
    self_check: tuple[dict[tuple[str, str], int], dict[tuple[str, str], str]],
) -> None:
    expected, _ = self_check
    assert expected[("selfcheck.feature", "Plain and bound")] == 1
    assert expected[("selfcheck.feature", "Outline fully bound")] == 2
    assert expected[("selfcheck.feature", "Outline with a name clash")] == 3


@pytest.mark.parametrize(
    "scenario",
    [
        "Only in a comment",  # `@scenario(` text in a comment or a docstring is not a binding
        "Function without the test prefix",  # not collected as a test
        "Bound but skipped",
        "Bound but xfailed",
        "Skipped by a condition",
        "Never mentioned",
    ],
)
def test_self_check_reports_these_as_unbound(
    self_check: tuple[dict[tuple[str, str], int], dict[tuple[str, str], str]], scenario: str
) -> None:
    _, reasons = self_check
    assert ("selfcheck.feature", scenario) in reasons


def test_self_check_reports_the_skip_reason_by_kind(
    self_check: tuple[dict[tuple[str, str], int], dict[tuple[str, str], str]],
) -> None:
    _, reasons = self_check
    assert "skip" in reasons[("selfcheck.feature", "Bound but skipped")]
    assert "xfail" in reasons[("selfcheck.feature", "Bound but xfailed")]
    assert reasons[("selfcheck.feature", "Only in a comment")] == "no collected test"


def test_self_check_accepts_the_real_bindings_and_every_outline_row(
    self_check: tuple[dict[tuple[str, str], int], dict[tuple[str, str], str]],
) -> None:
    _, reasons = self_check
    assert ("selfcheck.feature", "Plain and bound") not in reasons
    assert ("selfcheck.feature", "Outline fully bound") not in reasons
    # the `@scenario` decorator renders every examples row, so the clash scenario is bound too
    assert ("selfcheck.feature", "Outline with a name clash") not in reasons


# --- self-tests (M3 gate round 2): deselected markers and run-time skips ---
_MARKER_FEATURE = """\
Feature: Marker self-test

  @live
  Scenario: Live binding
    Given a thing

  @odoo
  Scenario: Odoo only binding
    Given a thing

  @deterministic @odoo
  Scenario: Deterministic odoo binding
    Given a thing

  @deterministic
  Scenario: Fine binding
    Given a thing
"""

_MARKER_MODULE = """\
import pytest
from pytest_bdd import scenario

FEATURE = {feature!r}


@pytest.mark.live
@scenario(FEATURE, "Live binding")
def test_live() -> None:
    pass


@pytest.mark.odoo
@scenario(FEATURE, "Odoo only binding")
def test_odoo() -> None:
    pass


@pytest.mark.odoo
@pytest.mark.deterministic
@scenario(FEATURE, "Deterministic odoo binding")
def test_det_odoo() -> None:
    pass


@scenario(FEATURE, "Fine binding")
def test_fine() -> None:
    pass
"""


def test_self_check_reports_a_live_or_odoo_only_marker_as_unbound(tmp_path: Path) -> None:
    import uuid

    from pytest_bdd.parser import FeatureParser

    (tmp_path / "markers.feature").write_text(_MARKER_FEATURE, encoding="utf-8")
    module = tmp_path / f"test_markers_{uuid.uuid4().hex}.py"
    module.write_text(
        _MARKER_MODULE.format(feature=str(tmp_path / "markers.feature")), encoding="utf-8"
    )
    bindings = collect_bindings([module], rootdir=tmp_path)
    feature = FeatureParser(str(tmp_path), "markers.feature", "utf-8").parse()
    expected = {("markers.feature", s.name): example_rows(s) for s in feature.scenarios.values()}
    reasons = unbound_reasons(expected, bindings)
    assert "live" in reasons[("markers.feature", "Live binding")]
    assert "odoo" in reasons[("markers.feature", "Odoo only binding")]
    assert ("markers.feature", "Deterministic odoo binding") not in reasons  # runs in make check
    assert ("markers.feature", "Fine binding") not in reasons


def test_the_deselection_rule_is_the_makefile_expression() -> None:
    from fakes.bdd_collection import deselected_by

    makefile = (Path(__file__).resolve().parents[2] / "Makefile").read_text()
    assert "PYTEST_MARKERS ?= not live and not (odoo and not deterministic)" in makefile
    assert deselected_by(frozenset({"live"})) == "live"
    assert deselected_by(frozenset({"live", "deterministic"})) == "live"
    assert deselected_by(frozenset({"odoo"})) == "odoo"
    assert deselected_by(frozenset({"odoo", "deterministic"})) is None
    assert deselected_by(frozenset({"deterministic", "security"})) is None


_SKIP_FEATURE = """\
Feature: Run-time skip self-test

  @deterministic
  Scenario: Step skips
    Given a skipping step

  @deterministic
  Scenario: Step xfails
    Given an xfailing step

  @deterministic
  Scenario: Passes
    Given a passing step

  @odoo
  Scenario: Odoo only is skipped for a missing container
    Given a skipping step
"""

_SKIP_STEPS = """\
import pytest
from pytest_bdd import given, scenario

FEATURE = {feature!r}


@given("a skipping step")
def _skip() -> None:
    pytest.skip("no container")


@given("an xfailing step")
def _xfail() -> None:
    pytest.xfail("later")


@given("a passing step")
def _ok() -> None:
    pass


@scenario(FEATURE, "Step skips")
def test_step_skips() -> None:
    pass


@scenario(FEATURE, "Step xfails")
def test_step_xfails() -> None:
    pass


@scenario(FEATURE, "Passes")
def test_passes() -> None:
    pass


@scenario(FEATURE, "Odoo only is skipped for a missing container")
def test_odoo_skip() -> None:
    pass


def test_plain_skip() -> None:
    pytest.skip("not a scenario")
"""


def _run_inner(pytester: pytest.Pytester, feature_name: str) -> dict[str, str]:
    from fakes.gated_guard import GatedSkipGuard

    feature = pytester.path / feature_name
    feature.write_text(_SKIP_FEATURE, encoding="utf-8")
    pytester.makepyfile(test_inner=_SKIP_STEPS.format(feature=str(feature)))
    run = pytester.inline_run(
        "-p",
        "no:cacheprovider",
        "-o",
        "asyncio_default_fixture_loop_scope=function",
        plugins=[GatedSkipGuard()],
    )
    outcomes: dict[str, str] = {}
    for report in run.getreports("pytest_runtest_logreport"):
        if report.when == "call" or report.outcome != "passed":
            outcomes[report.nodeid.split("::")[-1]] = report.outcome
    return outcomes


def test_a_run_time_skip_of_a_gated_scenario_is_a_failure(pytester: pytest.Pytester) -> None:
    out = _run_inner(pytester, "01_intake.feature")
    assert out["test_step_skips"] == "failed"
    assert out["test_step_xfails"] == "failed"


def test_the_failure_names_the_scenario_and_the_remedy(pytester: pytest.Pytester) -> None:
    from fakes.gated_guard import GatedSkipGuard

    feature = pytester.path / "02_classification.feature"
    feature.write_text(_SKIP_FEATURE, encoding="utf-8")
    pytester.makepyfile(test_inner=_SKIP_STEPS.format(feature=str(feature)))
    run = pytester.inline_run(
        "-p",
        "no:cacheprovider",
        "-o",
        "asyncio_default_fixture_loop_scope=function",
        plugins=[GatedSkipGuard()],
    )
    failed = [r for r in run.getreports("pytest_runtest_logreport") if r.failed]
    text = " ".join(str(r.longrepr) for r in failed)
    assert "gated scenario 'Step skips' was skipped at run time" in text
    assert "bind it or list it in DEFERRED" in text


def test_a_passing_gated_binding_is_unaffected(pytester: pytest.Pytester) -> None:
    assert _run_inner(pytester, "01_intake.feature")["test_passes"] == "passed"


def test_non_gated_skips_stay_skips(pytester: pytest.Pytester) -> None:
    out = _run_inner(pytester, "01_intake.feature")
    assert out["test_odoo_skip"] == "skipped"  # tagged @odoo only, not @deterministic
    assert out["test_plain_skip"] == "skipped"


def test_a_feature_outside_01_and_02_is_not_guarded(pytester: pytest.Pytester) -> None:
    out = _run_inner(pytester, "07_other.feature")
    assert out["test_step_skips"] == "skipped"
