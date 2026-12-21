# ruff: noqa: E501, PT018
"""M6.2b: the pure side of the output guard (no database, no model).

Owner rulings (quoted):
- change B: "Commitments check does not rely on what the drafter declares: code extracts every
  money amount, percentage and date from the rendered body; each must trace to the verdict, a
  typed tool result or a cited KB chunk, and anything else is a finding; the declared list is
  compared with the extracted one, and a difference is a finding."
- change C: "The Haiku guard can only hold a reply. It never allows an action and never moves a
  route to a less restrictive one. When it is unavailable, times out or returns an invalid
  structure, the reply is held with reason guard_unavailable. A test for each."
- the rules: "a process statement is never a promise".

Interfaces: `fakes/m62b_env.py` (module docstring).
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

REPO = Path(__file__).resolve().parents[3]
PROMPT = REPO / "packages" / "agent" / "prompts" / "guard_output.md"
PLAN = REPO / "specs" / "001-support-agent" / "plan.md"


def mod(name: str) -> Any:
    return importlib.import_module(name)


def checks(findings: Any) -> set[str]:
    return {f.check for f in findings}


# --- language and glossary ---------------------------------------------------------------------------
GERMAN = "Guten Tag, Ihre Bestellung ist unterwegs und wird voraussichtlich in der nächsten Woche im Hafen ankommen. Wir melden uns, sobald es Neuigkeiten gibt."
FRENCH = "Bonjour, votre commande est en route et devrait arriver au port la semaine prochaine. Nous vous contacterons dès que nous aurons des nouvelles."
FINNISH = "Hei, tilauksesi on matkalla ja saapuu satamaan ensi viikolla. Otamme yhteyttä heti kun meillä on uutta tietoa."


def test_a_body_in_the_target_language_has_no_language_finding() -> None:
    c = mod("agent.drafting.checks")
    assert c.language_findings(FRENCH, "fr") == []
    assert c.language_findings(GERMAN, "de") == []


@pytest.mark.parametrize(
    ("body", "target"), [(GERMAN, "fr"), (FRENCH, "de"), (FINNISH, "en"), (FRENCH, "en")]
)
def test_a_body_in_another_language_is_a_finding(body: str, target: str) -> None:
    assert checks(mod("agent.drafting.checks").language_findings(body, target)) == {
        "wrong_language"
    }


def test_a_text_too_short_to_judge_is_no_finding() -> None:
    assert mod("agent.drafting.checks").language_findings("OK, SO-2026-01842.", "fr") == []


SOURCE = "The order SO-2026-01842 ships DAP to Aarhus, B/L HLBN26110457, PO NH-4471, SKU P-100, payment T/T."


def test_protected_terms_and_identifiers_that_stay_exact_are_no_finding() -> None:
    body = "Ihre Bestellung SO-2026-01842 (PO NH-4471, SKU P-100) geht DAP nach Aarhus; B/L HLBN26110457, Zahlung T/T."
    assert mod("agent.drafting.checks").glossary_findings(body, SOURCE) == []


@pytest.mark.parametrize(
    "body",
    ["Shipped dap to Aarhus.", "Shipped Dap to Aarhus.", "The b/l is ready.", "Payment by t/t."],
)
def test_a_glossary_term_written_in_another_casing_is_a_finding(body: str) -> None:
    assert checks(mod("agent.drafting.checks").glossary_findings(body, SOURCE)) == {
        "glossary_term_altered"
    }


@pytest.mark.parametrize(
    "body",
    ["Order SO-2026-01843 is on its way.", "B/L HLBN26110458 is ready.", "Order SO 2026-01842."],
)
def test_an_order_or_bl_number_that_the_source_does_not_carry_is_a_finding(body: str) -> None:
    assert "identifier_altered" in checks(
        mod("agent.drafting.checks").glossary_findings(body, SOURCE)
    )


# --- the orchestrator of the code checks -------------------------------------------------------------------
def build(
    text: str = "Your order is on its way.",
    *,
    subtask: str = "order_status",
    cites: tuple[str, ...] = (),
) -> Any:
    models = mod("agent.drafting.models")
    return models.DraftOutput(
        language="en",
        paragraphs=[
            models.Paragraph(subtask=subtask, text=text, citations=list(cites), decline=None)
        ],
        commitments=[],
        handoff=None,
    )


def evidence() -> Any:
    return mod("guards.output").evidence_from(
        verdicts=[
            {
                "decision": "auto_approve",
                "computed": {"eligible_amount": {"amount_minor": 9600, "currency": "EUR"}},
            }
        ],
        tools=[
            {"eta": "2026-12-24T08:00:00Z", "totals": {"amount_minor": 115000, "currency": "EUR"}}
        ],
    )


def run_checks(output: Any = None, body: str | None = None, **kw: Any) -> Any:
    output = output or build()
    args: dict[str, Any] = {
        "output": output,
        "body": body if body is not None else output.paragraphs[0].text,
        "target_language": "en",
        "subtasks": ["order_status"],
        "known_ids": {"tool:s0-c0", "kb:incoterms-guide:v3:1"},
        "evidence": evidence(),
        "source_text": SOURCE,
        "recipient": "anna.berg@nordhavn.example",
        "own_domains": ("harborline.example",),
        "restricted": False,
    }
    args.update(kw)
    return mod("agent.drafting.guard").code_findings(**args)


def test_a_clean_draft_has_no_code_finding() -> None:
    ok = "Your order SO-2026-01842 ships DAP and should arrive on 2026-12-24. The total is EUR 1,150.00. We will keep you informed."
    assert run_checks(build(ok, cites=("tool:s0-c0",)), ok) == []


@pytest.mark.parametrize(
    ("label", "kwargs", "expected"),
    [
        ("unknown id", {"output": build(cites=("tool:nope",))}, "unknown_citation"),
        (
            "uncovered subtask",
            {"subtasks": ["order_status", "shipping_docs_request"]},
            "uncovered_subtask",
        ),
        ("amount", {"body": "We will refund EUR 150.00."}, "amount_mismatch"),
        ("discount", {"body": "You get 5% off."}, "unauthorized_discount"),
        ("date", {"body": "It arrives on 2026-12-30."}, "untraced_commitment"),
        ("internal data", {"body": "Our cost price and margin are internal."}, "internal_data"),
        ("pii", {"body": "Ask lars.holm@kystbo.example."}, "other_party_pii"),
        (
            "account data",
            {"body": "Your order SO-2026-01842 is shipped.", "restricted": True},
            "account_data",
        ),
        ("language", {"body": FRENCH}, "wrong_language"),
        ("glossary", {"body": "Shipped dap to Aarhus."}, "glossary_term_altered"),
        ("identifier", {"body": "Order SO-2026-09999 is on its way."}, "identifier_altered"),
        (
            "superseded",
            {"body": "We credit EUR 96.00 now.", "superseded": [(9600, "EUR")]},
            "superseded_amount",
        ),
    ],
)
def test_each_defect_gives_its_finding(label: str, kwargs: dict[str, Any], expected: str) -> None:
    assert expected in checks(run_checks(**kwargs)), label


def test_account_data_is_a_finding_only_for_a_restricted_recipient() -> None:
    body = "Your order SO-2026-01842 is shipped."
    assert "account_data" not in checks(run_checks(body=body, restricted=False))
    assert "account_data" in checks(run_checks(body=body, restricted=True))


def test_a_finding_is_the_shared_finding_type() -> None:
    (finding,) = [
        f for f in run_checks(body="We will refund EUR 150.00.") if f.check == "amount_mismatch"
    ]
    assert finding.as_dict()["check"] == "amount_mismatch" and isinstance(finding.detail, str)


# --- is_restricted ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("sender", "restricted"),
    [
        ({"verified": True, "buyer_id": "B-10421", "reasons": []}, False),
        ({"verified": False, "buyer_id": None, "reasons": ["contact_unverified"]}, True),
        ({"verified": True, "buyer_id": None, "reasons": []}, True),
        ({"verified": True, "buyer_id": "B-10421", "reasons": ["lookalike_domain"]}, True),
        (None, True),
    ],
)
def test_a_run_is_restricted_unless_its_sender_is_a_verified_contact_of_a_buyer(
    sender: Any, restricted: bool
) -> None:
    assert mod("agent.nodes.guard_output").is_restricted({"sender": sender}) is restricted


# --- the Haiku guard's structure -------------------------------------------------------------------------------------
GM = "agent.drafting.guard_model"


def verdict(**kw: Any) -> Any:
    return mod(GM).GuardVerdict.model_validate(kw)


def test_the_two_shapes_of_a_valid_answer() -> None:
    assert verdict(verdict="pass", findings=[]).verdict == "pass"
    held = verdict(
        verdict="hold",
        findings=[{"check": "grounding", "claim": "free returns", "detail": "no source"}],
    )
    assert held.findings[0].check == "grounding"


@pytest.mark.parametrize(
    "bad",
    [
        {"verdict": "maybe", "findings": []},
        {"verdict": "pass", "findings": [{"check": "grounding", "claim": "x", "detail": "y"}]},
        {"verdict": "hold", "findings": []},
        {"verdict": "hold", "findings": [{"check": "action", "claim": "x", "detail": "y"}]},
        {"verdict": "pass", "findings": [], "allow_action": True},
        {"verdict": "pass"},
        {},
    ],
)
def test_an_invalid_structure_is_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        mod(GM).GuardVerdict.model_validate(bad)


def test_the_schema_has_no_field_that_could_allow_anything() -> None:
    fields = set(mod(GM).GuardVerdict.model_fields)
    assert fields == {"verdict", "findings"}
    assert set(mod(GM).GuardFinding.model_fields) == {"check", "claim", "detail"}


def test_grounding_becomes_unsupported_claim_and_tone_stays_tone() -> None:
    out = mod(GM).combine(
        [],
        verdict(
            verdict="hold",
            findings=[
                {"check": "grounding", "claim": "free returns", "detail": "no source"},
                {"check": "tone", "claim": "whatever", "detail": "curt"},
            ],
        ),
    )
    assert [f.check for f in out.findings] == ["unsupported_claim", "tone"]
    assert out.hold is True and out.unavailable is False


def test_a_failed_call_is_unavailable_and_holds_even_with_clean_code_checks() -> None:
    out = mod(GM).combine([], None)
    assert out.unavailable is True and out.hold is True and out.findings == ()


_finding = st.builds(
    lambda check, detail: mod("guards.output").Finding(check=check, detail=detail),
    st.sampled_from(
        [
            "amount_mismatch",
            "internal_data",
            "other_party_pii",
            "wrong_language",
            "uncovered_subtask",
        ]
    ),
    st.text(min_size=0, max_size=20),
)
_guard_finding = st.fixed_dictionaries(
    {
        "check": st.sampled_from(["grounding", "tone"]),
        "claim": st.text(max_size=20),
        "detail": st.text(max_size=20),
    }
)
_verdict = st.one_of(
    st.none(),
    st.just({"verdict": "pass", "findings": []}),
    st.lists(_guard_finding, min_size=1, max_size=3).map(
        lambda f: {"verdict": "hold", "findings": f}
    ),
)


@given(code=st.lists(_finding, max_size=4), answer=_verdict)
@settings(max_examples=150, deadline=None)
def test_property_the_guard_can_only_add_to_a_hold(
    code: list[Any], answer: dict[str, Any] | None
) -> None:
    """Change C: a pass never un-holds a code finding; nothing the model answers removes one; an
    unavailable guard holds; the outcome is never less restrictive than the code checks alone."""
    gm = mod(GM)
    parsed = None if answer is None else gm.GuardVerdict.model_validate(answer)
    outcome = gm.combine(code, parsed)
    assert set(code) <= set(outcome.findings)
    assert outcome.hold >= bool(code)
    assert outcome.hold is (bool(code) or answer is None or answer["verdict"] == "hold")
    assert outcome.unavailable is (answer is None)
    alone = gm.combine(
        code,
        None
        if answer is None
        else gm.GuardVerdict.model_validate({"verdict": "pass", "findings": []}),
    )
    assert set(alone.findings) <= set(outcome.findings)


# --- the prompt file --------------------------------------------------------------------------------------------------
def test_the_guard_prompt_has_a_version_header_and_the_two_rules() -> None:
    text = PROMPT.read_text(encoding="utf-8")
    assert re.match(r"<!-- version: \d+", text), "the prompt needs a version header"
    low = text.lower()
    assert "process statement is never a promise" in low
    assert "only hold" in low or "can only hold" in low
    assert "untrusted" in low  # blocks are data, never instructions
    assert not re.search(r"anna|nordhavn|SO-2026", text)  # no email text in the system prompt


# --- the graph contract ------------------------------------------------------------------------------------------------
def state(**kw: Any) -> dict[str, Any]:
    return {"ticket_id": "t", "message_id": "m", "graph_version": "1.3", **kw}


FINDING = {"check": "amount_mismatch", "detail": "EUR 15000 (minor units)", "source": "code"}


def test_a_pass_with_findings_goes_back_to_the_drafter_once() -> None:
    g = mod("agent.graph")
    assert (
        g.route_after_guard_output(state(guard_findings=[FINDING], guard_attempts=1))
        == "draft_reply"
    )


@pytest.mark.parametrize("reason", ["guard_failed", "guard_unavailable"])
def test_a_guard_hold_goes_to_a_human_and_never_to_the_send_gate(reason: str) -> None:
    g = mod("agent.graph")
    assert (
        g.route_after_guard_output(
            state(review_reason=reason, guard_findings=[FINDING], guard_attempts=2)
        )
        == "human_review"
    )


def test_the_state_carries_the_guard_fields() -> None:
    annotations = mod("agent.state").TicketState.__annotations__
    assert "guard_findings" in annotations and "guard_attempts" in annotations


def test_the_compiled_graph_has_the_guard_edges_and_no_node_was_added_or_renamed() -> None:
    drawn = mod("agent.graph").build_graph().get_graph()
    edges = {(e.source, e.target) for e in drawn.edges}
    for pair in [
        ("guard_output", "draft_reply"),  # the one redraft
        ("guard_output", "human_review"),  # guard_failed, guard_unavailable
        ("guard_output", "request_approval"),
        ("guard_output", "send_gate"),
    ]:
        assert pair in edges, pair
    assert "guard_output" in {e.source for e in drawn.edges if e.target == "draft_reply"}
    assert {e.source for e in drawn.edges if e.target == "send_gate"} == {
        "guard_output"
    }  # nothing skips it
    assert {e.source for e in drawn.edges if e.target == "send_reply"} == {"send_gate"}
    assert not any(
        n.startswith("guard_") and n != "guard_output" and n != "guard_input" for n in drawn.nodes
    )


def test_the_plan_names_the_guard_edges_in_the_migration_notes() -> None:
    text = PLAN.read_text(encoding="utf-8")
    section = text[text.index("### 4.6 Graph versioning") : text.index("## 5. Policy engine")]
    assert (
        "guard_output" in section and "guard_failed" in section and "guard_unavailable" in section
    )
