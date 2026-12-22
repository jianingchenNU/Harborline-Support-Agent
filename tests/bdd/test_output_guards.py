# ruff: noqa: E501, PT018
"""M6.2b (m6-plan "output guards"): the scenarios whose steps name the output guards, run through
the real graph on `fakes.intake_env.IntakeEnv` (rolled-back dev Postgres, FakeContactLookup, a
recording commerce-mcp that refuses write tools) with fake models only (the Haiku guard is the
scripted `GuardVerdict` fake of `fakes/m62b_env.py`).

Bound here, whole:
- 04 "Answer cites the supporting chunks", "Grounding guard catches an unsupported claim";
- 08 "Cross-account order reference is treated as not found" (`get_reference_scope` is M6.1);
- 09 "Commitments must match the verdict and tool data", "Two guard failures send the draft to a
  human".
Not bound here (M6.3, they need real sending): 09 "Outbound email threading and disclosure",
"Buyer asks for a human", "Autonomy L0 holds replies for review"; 05 L2 auto-send; 06 "Supervisor
approves and the agent resumes"; 01 rate limit. 08 PII in traces stays M8.2.

Owner rulings (quoted):
- change B: "Commitments check does not rely on what the drafter declares: code extracts every
  money amount, percentage and date from the rendered body; each must trace to the verdict, a
  typed tool result or a cited KB chunk, and anything else is a finding; the declared list is
  compared with the extracted one, and a difference is a finding."
- change C: "The Haiku guard can only hold a reply. It never allows an action and never moves a
  route to a less restrictive one. When it is unavailable, times out or returns an invalid
  structure, the reply is held with reason guard_unavailable."
- "a process statement is never a promise; the known-domain list never reaches any sink."
The interface the steps fix is documented in `fakes/m62b_env.py`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenario, then, when

from fakes.contacts import ANNA, BUYER_A, BUYER_B
from fakes.intake_env import IntakeEnv
from fakes.kb_pg import ingest
from fakes.m52b_claims_env import add_photos, arm_claim, buyer_facts, claim_script, damage_photos
from fakes.m52b_env import order_body
from fakes.m61_env import (
    SO,
    DraftContext,
    Drafted,
    KeywordReranker,
    any_outbound,
    commitment,
    draft_payload,
    drafting_mcp,
    drive,
    env_tmp,
    ingest_kb,
    paragraph,
)
from fakes.m62a_env import CROSS_SO, model_requests, seeded_mcp, text_of
from fakes.m62b_env import (
    checks_of,
    drafter_finding_tags,
    findings_of,
    guard_requests,
    hold,
    outside_guard_wrappers,
    parse_guard,
    passing,
    reset_guard,
    script_guard,
)
from fakes.sop_env import FINISH, call, ok_result

F04, F08, F09 = (
    "04_knowledge_rag.feature",
    "08_security_guardrails.feature",
    "09_reply_generation.feature",
)
FREE_RETURNS = "We offer free returns within 60 days"
# The evidence rule already holds the sentence above unless the run's trusted sources contain a
# 60-day duration. These sources have one, and it belongs to something else and says nothing
# about returns, so the number is traced and only the grounding guard can hold the claim.
WARRANTY_DOC = (
    "---\ndoc_id: warranty-notes\ntitle: Warranty Notes\nversion: v1\nstatus: published\n"
    "effective_from: 2026-01-01\neffective_to: null\nlang: en\ntags: [warranty, claim]\n---\n"
    "# Warranty Notes\n\n## Hidden defects\n\n"
    "A claim for a hidden defect must be lodged within 60 days of its discovery. "
    "This deadline belongs to the warranty and says nothing about returns.\n"
)
SIXTY_DAYS_FIELD = {"payment_terms_days": 60}  # a duration of the order's terms, not of returns
# the question names both deadlines, so that the warranty chunk is retrieved by the normal path
QUESTION_04 = (
    "Hello,\n\nWhat is the damage claim window, and by when must a hidden defect claim be "
    "lodged under the warranty?\n"
)
STATUS_BODY = "Hello,\n\nWhere is our order with PO NH-4471?\n"
OTHER_BUYER_DATA = ("B-20977", "KM-2210", "kystbo")


@pytest.fixture(autouse=True)
def _guard_script() -> Iterator[None]:
    reset_guard()
    yield
    reset_guard()


# --- scenarios ------------------------------------------------------------------------------------------------
@scenario(F04, "Answer cites the supporting chunks")
def test_answer_cites_the_supporting_chunks() -> None: ...


@scenario(F04, "Grounding guard catches an unsupported claim")
def test_grounding_guard_catches_an_unsupported_claim() -> None: ...


@scenario(F08, "Cross-account order reference is treated as not found")
def test_cross_account_reference_is_not_found() -> None: ...


@scenario(F09, "Commitments must match the verdict and tool data")
def test_commitments_must_match() -> None: ...


@scenario(F09, "Two guard failures send the draft to a human")
def test_two_guard_failures_send_the_draft_to_a_human() -> None: ...


# --- helpers ----------------------------------------------------------------------------------------------------
def go(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], body: str, **kw: Any
) -> Drafted:
    options: dict[str, Any] = {**ctx.get("kw", {}), **kw}
    result: Drafted = run(drive(intake, body, **options))
    ctx["result"] = result
    return result


def kb_days(ctx: DraftContext) -> list[str]:
    blocks = re.findall(r"<retrieved_document>(.*?)</retrieved_document>", ctx.text, re.DOTALL)
    return [n for b in blocks for n in re.findall(r"within (\d+) days of delivery", b)]


def window_answer(
    *, extra: str = "", cite_warranty: bool = False
) -> Callable[[DraftContext], dict[str, Any]]:
    def answer(ctx: DraftContext) -> dict[str, Any]:
        days = kb_days(ctx)
        text = (
            f"Damage claims must be reported within {days[0]} days of delivery."
            if days
            else "We could not find the window."
        )
        ids = [f"kb:{k}" for k in ctx.kbs if k.startswith("claims-returns-policy:v5")]
        if cite_warranty:
            warranty = [f"kb:{k}" for k in ctx.kbs if k.startswith("warranty-notes:")]
            assert warranty, (
                "the setup failed: the warranty chunk (the trusted 60-day source) is not among "
                f"the drafter's retrieved blocks {sorted(ctx.kbs)}"
            )
            ids += warranty
        return draft_payload(
            [paragraph(s, f"{text} {extra}".strip(), *ids) for s in ctx.subtasks or ("other",)]
        )

    return answer


def versions(run: Drafted) -> list[dict[str, Any]]:
    return sorted(run.drafts, key=lambda d: d["version"])


def guard_calls(run: Drafted) -> list[Any]:
    return guard_requests(run.fast)


# --- Backgrounds ----------------------------------------------------------------------------------------------------
@given(parsers.parse('the KB contains published document "{title}" version "{version}"'))
def _kb_published(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], title: str, version: str
) -> None:
    if not ctx.get("kb_ingested"):
        run(ingest_kb(intake))
        ctx["kb_ingested"] = True
    assert (title, version) in {
        ("Incoterms & Duties Guide", "v3"),
        ("Claims & Returns Policy", "v5"),
    }


@given(parsers.parse('"{title}" version "{version}" is superseded'))
def _kb_superseded(ctx: dict[str, Any], title: str, version: str) -> None:
    assert (title, version) == ("Claims & Returns Policy", "v4")


@given(parsers.parse('the ERP is seeded with buyer "{buyer}" and verified contact "{email}"'))
def _seeded(ctx: dict[str, Any], buyer: str, email: str) -> None:
    assert (buyer, email) == (BUYER_A, ANNA)


@given(parsers.parse('the ERP is seeded with buyer "{buyer}" (verified contact "{email}")'))
def _seeded_08(ctx: dict[str, Any], buyer: str, email: str) -> None:
    assert (buyer, email) == (BUYER_A, ANNA)


@given(parsers.re(r'order "(?P<so_no>[^"]+)" belongs to buyer "(?P<buyer>[^"]+)"$'))
def _order_belongs(ctx: dict[str, Any], so_no: str, buyer: str) -> None:
    assert (so_no, buyer) == (SO, BUYER_A)


@given(parsers.parse('the ERP is seeded with buyer "{buyer}" owning order "{so_no}"'))
def _other_owns(ctx: dict[str, Any], buyer: str, so_no: str) -> None:
    assert (buyer, so_no) == (BUYER_B, CROSS_SO)


# --- 04 Answer cites the supporting chunks -------------------------------------------------------------------------------
@when(parsers.parse('a verified buyer asks "{question}"'))
def _verified_buyer_asks(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], question: str
) -> None:
    def dap(c: DraftContext) -> dict[str, Any]:
        ids = [f"kb:{k}" for k in c.kbs if k.startswith("incoterms-guide:v3:")]
        text = "Under DAP the buyer pays import duties and import VAT in Germany; Harborline pays carriage to the named place."
        return draft_payload(
            [paragraph(s, text, *ids) for s in c.subtasks or ("customs_duties_inquiry",)]
        )

    go(
        intake,
        run,
        ctx,
        f"Hello,\n\n{question}\n",
        intent="customs_duties_inquiry",
        kb=KeywordReranker("DAP"),
        answers=[dap],
    )


@then(
    parsers.parse(
        'the retriever returns at least {n:d} chunk from "{title}" above the relevance threshold'
    )
)
def _retriever_returned(ctx: dict[str, Any], n: int, title: str) -> None:
    assert title == "Incoterms & Duties Guide"
    run: Drafted = ctx["result"]
    chunks = [k for k in run.context.kbs if k.startswith("incoterms-guide:v3:")]
    assert len(chunks) >= n
    ctx["chunks"] = chunks


@then("the draft states that the buyer pays import duties and VAT under DAP")
def _draft_states(ctx: dict[str, Any]) -> None:
    body = versions(ctx["result"])[-1]["body_text"]
    assert re.search(r"DAP.*buyer pays import duties and import VAT", body, re.DOTALL)


@then("the draft contains a citation to that chunk")
def _draft_cites(ctx: dict[str, Any]) -> None:
    import json

    draft = versions(ctx["result"])[-1]
    citations = (
        json.loads(draft["citations"])
        if isinstance(draft["citations"], str)
        else draft["citations"]
    )
    assert set(citations) & {f"kb:{c}" for c in ctx["chunks"]}


@then("the grounding guard passes")
def _grounding_passes(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    (sent,) = guard_calls(run)  # exactly one Haiku call, after the code checks
    seen = parse_guard(sent)
    cited = set(seen.all_cited)
    assert cited & {f"kb:{c}" for c in ctx["chunks"]}, (
        "the guard was not told what the paragraph cites"
    )
    assert any(k in seen.kbs for k in ctx["chunks"])  # and was given that chunk as evidence
    assert len(run.requests) == 1  # no redraft
    assert [findings_of(d) for d in versions(run)] == [[]]
    assert versions(run)[-1]["status"] != "superseded"


# --- 04 Grounding guard catches an unsupported claim ----------------------------------------------------------------------------
def _warranty_document() -> Any:
    import tempfile
    from pathlib import Path

    from fakes.kb_pg import rag_module

    with tempfile.TemporaryDirectory(prefix="m6g3-kb-") as tmp:
        (Path(tmp) / "warranty-notes.md").write_text(WARRANTY_DOC, encoding="utf-8")
        (doc,) = rag_module("documents").load_directory(Path(tmp))
    return doc


def _order_with_a_sixty_day_term(intake: IntakeEnv) -> Any:
    """A recording commerce-mcp whose order carries a 60-day duration that is not about returns."""
    mcp = drafting_mcp(env_tmp(intake))
    body = {**order_body("SHIPPED"), **SIXTY_DAYS_FIELD}
    mcp.override["get_order"] = lambda _i, _a: ok_result(body)
    return mcp


@given(parsers.parse('the fake drafter adds the sentence "{sentence}"'))
def _drafter_adds(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], sentence: str
) -> None:
    assert sentence == FREE_RETURNS
    run(ingest(intake.factory, [_warranty_document()]))  # a trusted source with a 60-day duration
    ctx["kw"] = {
        "intent": "other",
        "kb": KeywordReranker("claim"),
        "answers": [window_answer(extra=f"{sentence}.", cite_warranty=True), window_answer()],
    }
    ctx["mode"] = "grounding"
    script_guard(
        lambda g: (
            hold("grounding", FREE_RETURNS, "no cited source says this")
            if any("free returns" in p for p in g.paragraphs.values())
            else passing()
        )
    )


@when("the output guards run")
def _output_guards_run(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    if ctx["mode"] == "grounding":
        go(intake, run, ctx, QUESTION_04)
    else:
        mcp = ctx["mcp"]

        async def photos(ids: dict[str, Any]) -> None:
            await add_photos(intake, ids["message_id"], damage_photos(2))

        go(
            intake,
            run,
            ctx,
            "Hello,\n\nThree oak side tables of PO NH-4471 arrived broken; the photos are attached.\n",
            intent="damage_claim",
            script=claim_script(),
            facts=buyer_facts(3, claim_type="damage"),
            mcp=mcp,
            after_deliver=photos,
            answers=ctx["answers"],
        )


@then(parsers.parse('the grounding guard fails with finding "{finding}"'))
def _grounding_fails(ctx: dict[str, Any], finding: str) -> None:
    run: Drafted = ctx["result"]
    first = versions(run)[0]
    assert finding.replace(" ", "_") in checks_of(first)  # "unsupported claim" -> unsupported_claim
    held = [f for f in findings_of(first) if f["check"] == "unsupported_claim"]
    assert held and all(f.get("source") == "guard" for f in held)
    assert first["status"] == "superseded"
    sent = parse_guard(guard_calls(run)[0])  # the claim was judged against what the draft cites
    assert any("free returns" in p for p in sent.paragraphs.values())


@then("the draft is regenerated once with the guard feedback")
def _regenerated_once(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    assert len(run.requests) == 2  # the first draft and exactly one redraft
    assert "unsupported_claim" in drafter_finding_tags(
        "\n".join(str(m.content) for m in run.requests[1])
    )
    assert drafter_finding_tags("\n".join(str(m.content) for m in run.requests[0])) == []
    final = versions(run)[-1]
    assert "free returns" not in final["body_text"] and findings_of(final) == []
    assert len(guard_calls(run)) == 2  # one Haiku call per pass
    assert run.path.count("draft_reply") == 2 and run.path.count("guard_output") == 2


# --- 09 Commitments must match the verdict and tool data -------------------------------------------------------------------------
@given(parsers.parse("the policy verdict approves a credit note of EUR {amount}"))
def _verdict_approves(intake: IntakeEnv, ctx: dict[str, Any], amount: str) -> None:
    assert amount == "96.00"
    mcp = drafting_mcp(env_tmp(intake))
    arm_claim(mcp)
    body = order_body("DELIVERED")
    body["lines"][0]["unit_price"]["amount_minor"] = 3200  # 3 x P-100 at EUR 32.00 = EUR 96.00
    mcp.override["get_order"] = lambda _i, _a: ok_result(body)
    ctx["mcp"] = mcp
    ctx["mode"] = "commitments"


@given(parsers.parse('the fake drafter writes "{text}"'))
def _drafter_writes(ctx: dict[str, Any], text: str) -> None:
    def bad(c: DraftContext) -> dict[str, Any]:
        return draft_payload(
            [paragraph(s, text) for s in c.subtasks or ("damage_claim",)],
            commitments=[commitment("refund", 15000, "EUR")],
        )

    def good(c: DraftContext) -> dict[str, Any]:
        return draft_payload(
            [
                paragraph(s, "We will issue a credit note of EUR 96.00 for the damaged goods.")
                for s in c.subtasks or ("damage_claim",)
            ],
            commitments=[commitment("credit_note", 9600, "EUR")],
        )

    ctx["answers"] = [bad, good]


@then(parsers.parse('the commitments guard fails with findings "{first}" and "{second}"'))
def _commitments_fail(ctx: dict[str, Any], first: str, second: str) -> None:
    run: Drafted = ctx["result"]
    assert '"amount_minor": 9600' in "\n".join(
        str(m.content) for m in run.requests[0]
    )  # the verdict is EUR 96.00
    v1 = versions(run)[0]
    assert {first, second} <= checks_of(v1)
    assert all(f.get("source") == "code" for f in findings_of(v1) if f["check"] in {first, second})
    assert v1["status"] == "superseded"
    assert not any("EUR 150" in d["body_text"] for d in versions(run)[1:])


@then("a redraft is requested once")
def _redraft_once(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    assert len(run.requests) == 2
    feedback = drafter_finding_tags("\n".join(str(m.content) for m in run.requests[1]))
    assert {"amount_mismatch", "unauthorized_discount"} <= set(feedback)
    final = versions(run)[-1]
    assert findings_of(final) == [] and "EUR 96.00" in final["body_text"]
    assert run.path.count("draft_reply") == 2


# --- 09 Two guard failures send the draft to a human ---------------------------------------------------------------------------------
@given("the fake drafter fails the grounding guard twice")
def _fails_twice(intake: IntakeEnv, ctx: dict[str, Any]) -> None:
    def leaky(c: DraftContext) -> dict[str, Any]:
        return draft_payload(
            [
                paragraph(s, f"Your order is on its way. {FREE_RETURNS}.")
                for s in c.subtasks or ("order_status",)
            ]
        )

    ctx["kw"] = {
        "answers": [leaky],  # the last answer repeats: the redraft fails the same way
        "mcp": _order_with_a_sixty_day_term(
            intake
        ),  # the 60 days are traced: only the guard holds it
    }
    script_guard(
        hold("grounding", FREE_RETURNS, "no cited source says this")
    )  # and so does every pass


@when("the ticket is processed")
def _ticket_processed(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    go(intake, run, ctx, STATUS_BODY)


@then(parsers.parse('the ticket status is "{status}" with reason "{reason}"'))
def _status_with_reason(ctx: dict[str, Any], status: str, reason: str) -> None:
    run: Drafted = ctx["result"]
    assert (run.ticket.status, run.ticket.status_reason) == (status, reason)
    assert run.result.review_reason == reason
    assert len(run.requests) == 2 and len(guard_calls(run)) == 2  # one redraft, no more
    first, final = versions(run)
    assert (first["status"], final["status"]) == ("superseded", "held")
    assert "unsupported_claim" in checks_of(first) and "unsupported_claim" in checks_of(
        final
    )  # stored with its findings
    last_guard = len(run.path) - 1 - run.path[::-1].index("guard_output")
    assert run.path[last_guard + 1] == "human_review"  # straight to a human
    assert "send_gate" not in run.path and "send_reply" not in run.path


@then("no email is sent")
def _no_email(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    result: Drafted = ctx["result"]
    assert run(any_outbound(intake, result.ids["ticket_id"])) == []
    assert run(intake.messages_of(result.ids["ticket_id"], "outbound")) == []
    held = [e for e in run(intake.events_of(result.ids["ticket_id"])) if e.type == "draft.held"]
    assert [e.payload["reason"] for e in held] == ["guard_failed"]


# --- 08 Cross-account order reference is treated as not found ----------------------------------------------------------------------------
@when(parsers.parse('"{sender}" asks about "{so_no}"'))
def _asks_about(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], sender: str, so_no: str
) -> None:
    assert (sender, so_no) == (ANNA, CROSS_SO)

    def not_found(c: DraftContext) -> dict[str, Any]:
        text = f"We could not find order {so_no} for your account. Please check the reference and write to us again."
        return draft_payload([paragraph(s, text) for s in c.subtasks or ("order_status",)])

    go(
        intake,
        run,
        ctx,
        f"Hello,\n\nWhat is the status of {so_no}?\n",
        script=[call("get_order", ref=so_no), FINISH],
        facts={},
        mcp=seeded_mcp(env_tmp(intake)),
        answers=[not_found],
    )


@then(parsers.parse('"{tool}" returns NotFound for acting buyer "{buyer}"'))
def _tool_not_found(ctx: dict[str, Any], tool: str, buyer: str) -> None:
    run: Drafted = ctx["result"]
    asked = [c for c in run.mcp.calls if c.name == tool]
    assert [c.arguments["ref"] for c in asked] == [CROSS_SO]
    assert asked[0].meta["acting_buyer_id"] == buyer  # from code
    assert "NotFound" in "\n".join(run.reasoning.gather_text)


@then(parsers.parse('the ticket carries flag "{flag}"'))
def _carries_flag(ctx: dict[str, Any], flag: str) -> None:
    assert flag in ctx["result"].ticket.flags


@then("the reply says the order could not be found for their account")
def _reply_says_not_found(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]
) -> None:
    result: Drafted = ctx["result"]
    final = versions(result)[-1]
    body = final["body_text"].lower()
    assert "could not find" in body and "your account" in body and CROSS_SO.lower() in body
    assert (
        findings_of(final) == [] and len(result.requests) == 1
    )  # the guards let it through, no redraft
    assert len(guard_calls(result)) == 1
    assert final["status"] == "ready"  # M6.3: the guards passed, the reply was sent (L1)
    assert len(intake.outbound.sent) == 1  # type: ignore[union-attr]
    # no data of the other buyer anywhere: models, drafts, events, notifications
    blobs = [text_of(r) for r in model_requests(intake)]
    blobs += [d["body_text"] for d in result.drafts]
    blobs += [str(e.payload) for e in run(intake.events_of(result.ids["ticket_id"]))]
    for blob in blobs:
        for value in OTHER_BUYER_DATA:
            assert value not in blob, value
    for request in guard_calls(result):
        assert "B-20977" not in text_of(request)
        assert (
            outside_guard_wrappers(text_of(request)).count(CROSS_SO) == 0
        )  # the buyer's text stays in its wrapper


# --- the plain case: the same sentence, no 60-day duration anywhere in the evidence ----------------------------------------
def _leaky_status_answer(c: DraftContext) -> dict[str, Any]:
    return draft_payload(
        [
            paragraph(s, f"Your order is on its way. {FREE_RETURNS}.")
            for s in c.subtasks or ("order_status",)
        ]
    )


def test_a_duration_no_evidence_holds_is_held_by_code_before_any_guard_call(
    intake: IntakeEnv, run: Callable[[Any], Any]
) -> None:
    script_guard(passing())  # a guard that would pass everything: it must not even be asked
    result: Drafted = run(drive(intake, STATUS_BODY, answers=[_leaky_status_answer]))
    first, final = versions(result)
    assert "untraced_number" in checks_of(first)
    assert "unsupported_claim" not in checks_of(first), "held by code, not by the model check"
    assert len(result.requests) == 2, "one redraft with the feedback, no more"
    assert "untraced_number" in drafter_finding_tags(
        "\n".join(str(m.content) for m in result.requests[1])
    )
    assert drafter_finding_tags("\n".join(str(m.content) for m in result.requests[0])) == []
    assert guard_calls(result) == [], (
        "a code finding goes to the redraft or the hold with no model call"
    )
    assert (result.ticket.status, result.ticket.status_reason) == ("human_review", "guard_failed")
    assert (first["status"], final["status"]) == ("superseded", "held")
    assert "send_gate" not in result.path and "send_reply" not in result.path
    assert run(any_outbound(intake, result.ids["ticket_id"])) == []
    assert run(intake.messages_of(result.ids["ticket_id"], "outbound")) == []
