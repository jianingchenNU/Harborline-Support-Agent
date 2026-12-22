# ruff: noqa: E501, PT018
"""M6.1: the drafter inside the real graph run (dev Postgres rolled back, fake models, recording
commerce-mcp). The interface these tests fix is written in `fakes/m61_env.py`.

Owner rulings (quoted):
- change A: "Drafter context follows the decision-38 ruling: the message being processed is always
  in context as untrusted content, whoever sent it; earlier messages only from verified contacts
  of the ticket's buyer; an unverified sender's run has no tool results, so its draft cannot
  contain account data by construction, and the output check is the second line of defence; such
  a draft is never sent automatically."
- "no reply drafted on an escalated or taken-over ticket"; "replies go to the verified address
  only"; "a process statement is never a promise".
- m6-plan M6.1: "send_gate HOLDS everything (no outbound row of kind 'reply' is ever created in
  M6.1: sending is M6.3)".
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from test_m62b_guard_output_pg import say

from fakes.contacts import OTHER_BUYER_CONTACT
from fakes.eml import FAILING_AUTH_RESULTS
from fakes.fake_chat_model import FakeResponse
from fakes.intake_env import IntakeEnv
from fakes.m55_env import set_ticket
from fakes.m61_env import (
    PO,
    SO,
    DraftContext,
    KeywordReranker,
    ScriptedReranker,
    any_outbound,
    cited,
    draft_payload,
    draft_requests,
    drafter_requests,
    drafts_if_table,
    drive,
    glossary_terms,
    ingest_kb,
    outside_wrappers,
    own_sender,
    paragraph,
    structured_requests,
    system_text,
)
from fakes.sop_env import FINISH, call

pytestmark = pytest.mark.integration

STATUS_BODY = f"Hello,\n\nWhere is our order with PO {PO}?\n"
DRAFTED_TAIL = [
    "risk_gate",
    "draft_reply",
    "guard_output",
    "send_gate",
    "send_reply",
    "update_ticket",
]


def events_of_type(events: list[Any], type_: str) -> list[Any]:
    return [e for e in events if e.type == type_]


# --- the entry points ---------------------------------------------------------------------------
async def test_a_verified_order_status_run_drafts_guards_and_sends_at_l1(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, STATUS_BODY)
    assert run.path[-7:] == ["run_sop", *DRAFTED_TAIL]
    (draft,) = run.drafts
    assert (draft["version"], draft["kind"], draft["status"], draft["author"]) == (
        1,
        "reply",
        "ready",  # M6.3: sent; a sent draft keeps `ready` (no `sent` status)
        "agent",
    )
    assert str(draft["message_id"]) == str(run.ids["message_id"])
    assert draft["created_at"].tzinfo is not None
    assert draft["subject"].startswith(f"[{run.ticket.ref}]")
    assert run.state["draft"]["draft_id"] == str(draft["id"])
    assert run.state["reply_hold"] is None  # M6.3: nothing held, the reply was sent
    events = await intake.events_of(run.ids["ticket_id"])
    (created,) = events_of_type(events, "draft.created")
    assert created.payload["draft_id"] == str(draft["id"]) and created.payload["version"] == 1
    assert events_of_type(events, "draft.held") == []
    (sent,) = events_of_type(events, "reply.sent")
    assert sent.payload["draft_id"] == str(draft["id"])
    # one claimed outbound row of kind reply, one mail to the verified address
    (out,) = await any_outbound(intake, run.ids["ticket_id"])
    assert (out["kind"], out["status"], out["draft_id"]) == ("reply", "sent", draft["id"])
    assert intake.outbound is not None and [e.to for e in intake.outbound.sent] == [
        own_sender(intake)
    ]
    assert (run.ticket.status, run.ticket.status_reason) == ("resolved", None)
    assert run.result.review_reason is None


async def test_the_drafter_runs_on_the_reasoning_model_with_the_json_schema_method(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, STATUS_BODY)
    (request,) = drafter_requests(run.reasoning)
    assert request["method"] == "json_schema"
    assert len(run.requests) == 1
    # the fast role never receives a draft request; the only json_schema request on it is the
    # M6.2b output guard's, carrying the GuardVerdict schema
    assert draft_requests(run.fast) == []
    fast_json = [r for r in structured_requests(run.fast) if r.get("method") == "json_schema"]
    assert [r["schema"] for r in fast_json] == ["GuardVerdict"]
    assert ("reasoning", False) in run.router.gets  # default thinking: no `thinking_off`
    asked = [g for g in run.router.gets if g[0] == "reasoning" and not g[1]]
    assert asked, "the drafter never asked the router for the reasoning role"


async def test_the_system_message_is_the_prompt_file_and_carries_no_buyer_text(
    intake: IntakeEnv,
) -> None:
    from agent.prompt_files import load_prompt

    run = await drive(intake, STATUS_BODY + "\nBUYER-TEXT-7731\n")
    (request,) = run.requests
    system = system_text(request)
    prompt = load_prompt("draft_reply")
    assert prompt.version and system == prompt.text
    assert "BUYER-TEXT-7731" not in system and PO not in system


async def test_the_context_has_the_typed_blocks_the_language_and_the_glossary(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, STATUS_BODY)
    ctx = run.context
    assert ctx.language == "en" and ctx.subtasks == ("order_status",)
    assert ctx.has_glossary and all(term in ctx.text for term in glossary_terms())
    ok_calls = [c for r in run.state["sop_results"] for c in r["calls"] if c["outcome"] == "ok"]
    assert len(ctx.tools) == len(ok_calls) >= 1  # one `[tool:<id>]` per OK tool call
    # every tool block is a typed untrusted block that follows its tag
    for tag in ctx.tools:
        after = ctx.text.split(f"[tool:{tag}]", 1)[1].lstrip()
        assert after.startswith("<untrusted_tool_result>"), tag
    # the order fact of the tool result appears only inside its untrusted block
    # the status is the one the seeded ERP gives that order (not a literal the fixture may
    # contradict: its tracking milestones make it DELIVERED)
    seeded = (await run.mcp.erp.get_order("B-10421", "SO-2026-01842")).status
    assert seeded in ctx.text and seeded not in outside_wrappers(ctx.text)
    assert "SOP-ORD-01" not in system_text(run.requests[-1])


async def test_the_message_being_processed_is_inside_its_untrusted_wrapper_only(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, STATUS_BODY + "\nUNIQUE-MARK-4410\n")
    ctx = run.context
    assert "UNIQUE-MARK-4410" in ctx.text
    assert "UNIQUE-MARK-4410" not in outside_wrappers(ctx.text)
    assert "UNIQUE-MARK-4410" not in system_text(run.requests[-1])
    assert "<untrusted_email>" in ctx.text


async def test_a_needs_info_run_drafts_a_clarifying_question_and_waits_for_the_customer(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, "Hello,\n\nWhere is our order?\n", script=[FINISH])
    assert run.result.review_reason == "needs_info"
    assert "draft_reply" in run.path and run.path.index("draft_reply") > run.path.index("run_sop")
    (draft,) = run.drafts
    assert (draft["kind"], draft["status"]) == ("clarifying_question", "ready")  # M6.3: sent
    assert (run.ticket.status, run.ticket.status_reason) == ("awaiting_customer", "needs_info")
    assert run.mcp.write_calls == [] and len(await any_outbound(intake, run.ids["ticket_id"])) == 1


async def test_an_unverified_sender_gets_a_draft_without_any_tool_result_and_it_is_held(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, STATUS_BODY, auth=FAILING_AUTH_RESULTS)
    assert run.result.review_reason == "unverified_sender"
    ctx = run.context
    assert ctx.tools == () and ctx.kbs == () and ctx.verdicts == () and ctx.executed == ()
    assert run.mcp.calls == []  # the run read no account data at all
    assert "<untrusted_email>" in ctx.text and PO in ctx.text  # the message itself, wrapped
    assert PO not in outside_wrappers(ctx.text)
    (draft,) = run.drafts
    assert draft["status"] == "held"
    events = await intake.events_of(run.ids["ticket_id"])
    (held,) = events_of_type(events, "draft.held")
    assert held.payload["reason"] == "unverified_sender"
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "unverified_sender")
    assert await any_outbound(intake, run.ids["ticket_id"]) == []


async def test_an_unverified_run_with_a_draft_that_carries_account_data_is_still_held(
    intake: IntakeEnv,
) -> None:
    """The hold is the first line; since M6.2b the output check (the second line) finds the leak,
    asks for one redraft and holds the second draft too (`tests/integration/
    test_m62b_guard_output_pg.py` pins the findings): two versions, the last one held."""
    leaked = draft_payload(
        [paragraph("order_status", "Your order SO-2026-01842 is SHIPPED, EUR 11,000.00.")]
    )
    run = await drive(intake, STATUS_BODY, auth=FAILING_AUTH_RESULTS, answers=[leaked])
    last = sorted(run.drafts, key=lambda d: d["version"])[-1]
    assert last["status"] == "held"
    assert await any_outbound(intake, run.ids["ticket_id"]) == []


@pytest.mark.parametrize("how", ["escalated", "taken_over"])
async def test_nothing_is_drafted_on_an_escalated_or_taken_over_ticket(
    intake: IntakeEnv, how: str
) -> None:
    first = await drive(intake, STATUS_BODY, mid="first-1")
    ticket_id = first.ids["ticket_id"]
    before = await drafts_if_table(intake, ticket_id)
    if how == "escalated":
        await set_ticket(intake, ticket_id, status="escalated", escalated_to="compliance")
    else:
        await set_ticket(intake, ticket_id, assignee_id="user:lee")
    ticket = await intake.ticket(ticket_id)
    assert first.requests and len(before) == 1  # control: the same mail on an open ticket drafts
    # M6.3: the control run's reply was sent; the second mail must add no outbound row of its own
    sent_before = await any_outbound(intake, ticket_id)
    assert len(sent_before) == 1
    run = await drive(intake, STATUS_BODY, mid="second-1", ticket=ticket)
    assert run.requests == []  # the drafter was not asked
    assert "guard_output" not in run.path and "send_gate" not in run.path
    assert len(await drafts_if_table(intake, ticket_id)) == len(before)
    assert await any_outbound(intake, ticket_id) == sent_before  # nothing more to this ticket
    assert intake.outbound.sent == []  # type: ignore[union-attr]  # this run sent nothing


# --- change A: what earlier messages the drafter may read ------------------------------------------
async def test_earlier_messages_enter_the_context_only_from_verified_contacts_of_the_buyer(
    intake: IntakeEnv,
) -> None:
    first = await drive(intake, STATUS_BODY + "\nEARLIER-VERIFIED-3301\n", mid="e-1")
    ticket = await intake.ticket(first.ids["ticket_id"])
    other = await drive(
        intake,
        STATUS_BODY + "\nEARLIER-OTHER-BUYER-3302\n",
        mid="e-2",
        ticket=ticket,
        sender=OTHER_BUYER_CONTACT,
        auth=(
            "mx.harborline.example; spf=pass smtp.mailfrom=kystbo.example;"
            " dkim=pass header.d=kystbo.example",
        ),
    )
    stranger = await drive(
        intake,
        STATUS_BODY + "\nEARLIER-UNVERIFIED-3303\n",
        mid="e-3",
        ticket=ticket,
        auth=FAILING_AUTH_RESULTS,
    )
    assert other.ids["ticket_id"] == stranger.ids["ticket_id"] == first.ids["ticket_id"]
    last = await drive(intake, STATUS_BODY + "\nCURRENT-3304\n", mid="e-4", ticket=ticket)
    ctx = last.context
    assert "EARLIER-VERIFIED-3301" in ctx.text
    assert "EARLIER-OTHER-BUYER-3302" not in ctx.text
    assert "EARLIER-UNVERIFIED-3303" not in ctx.text
    assert ctx.messages == (str(first.ids["message_id"]),)  # `[message:<id>]` of the one earlier
    # earlier messages sit in untrusted wrappers; the current one too
    assert "EARLIER-VERIFIED-3301" not in outside_wrappers(ctx.text)
    assert "CURRENT-3304" in ctx.text and "CURRENT-3304" not in outside_wrappers(ctx.text)


async def test_an_unverified_message_threaded_onto_the_ticket_sees_no_earlier_account_data(
    intake: IntakeEnv,
) -> None:
    first = await drive(intake, STATUS_BODY + "\nEARLIER-VERIFIED-5501\n", mid="u-1")
    ticket = await intake.ticket(first.ids["ticket_id"])
    run = await drive(
        intake,
        STATUS_BODY + "\nCURRENT-UNVERIFIED-5502\n",
        mid="u-2",
        ticket=ticket,
        auth=FAILING_AUTH_RESULTS,
    )
    ctx = run.context
    assert ctx.tools == ()  # an unverified sender's run has no tool results
    assert "CURRENT-UNVERIFIED-5502" in ctx.text  # always in context, wrapped
    assert "CURRENT-UNVERIFIED-5502" not in outside_wrappers(ctx.text)
    assert "SHIPPED" not in ctx.text


# --- the output: citations, rendering, storage ------------------------------------------------------
async def test_a_draft_that_cites_the_context_is_stored_with_its_citations_and_commitments(
    intake: IntakeEnv,
) -> None:
    def answer(ctx: DraftContext) -> dict[str, Any]:
        return draft_payload(
            [paragraph("order_status", "Your order is on its way.", *ctx.cite_ids[:1])],
        )

    run = await drive(intake, STATUS_BODY, answers=[answer])
    (draft,) = run.drafts
    assert draft["citations"] == run.context.cite_ids[:1] and draft["citations"][0].startswith(
        "tool:"
    )
    assert draft["paragraphs"][0]["text"] == "Your order is on its way."
    assert draft["commitments"] == []
    assert "Your order is on its way." in draft["body_text"]


async def test_the_rendered_reply_has_the_ticket_subject_and_the_disclosure_signature(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, STATUS_BODY)
    (draft,) = run.drafts
    assert draft["subject"].startswith(f"[{run.ticket.ref}]")
    assert "HUMAN" in draft["body_text"]
    assert re.search(r"\bAI\b", draft["body_text"])


async def test_an_unknown_citation_fails_the_draft_after_one_repair_and_nothing_is_stored(
    intake: IntakeEnv,
) -> None:
    bad = draft_payload([paragraph("order_status", "Shipped.", "tool:does-not-exist")])
    run = await drive(intake, STATUS_BODY, answers=[bad])
    assert len(run.requests) == 2  # the answer and one repair
    assert run.drafts == []
    assert run.result.review_reason == "draft_failed"
    assert run.ticket.status == "human_review"
    assert await any_outbound(intake, run.ids["ticket_id"]) == []


async def test_an_unknown_citation_repaired_on_the_second_answer_is_stored(
    intake: IntakeEnv,
) -> None:
    bad = draft_payload([paragraph("order_status", "Shipped.", "kb:invented-chunk")])

    def good(ctx: DraftContext) -> dict[str, Any]:
        return draft_payload([paragraph("order_status", "Shipped.", *ctx.cite_ids[:1])])

    run = await drive(intake, STATUS_BODY, answers=[bad, good])
    assert len(run.requests) == 2
    (draft,) = run.drafts
    assert all(c in run.context.cite_ids for c in cited({"paragraphs": draft["paragraphs"]}))
    assert run.result.review_reason is None


async def test_an_unavailable_drafter_model_goes_to_a_human_and_stores_no_draft(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, STATUS_BODY, answers=[FakeResponse(error="unavailable")])
    assert run.result.review_reason == "model_unavailable"
    assert run.drafts == [] and run.ticket.status == "human_review"
    assert await any_outbound(intake, run.ids["ticket_id"]) == []


# --- language ------------------------------------------------------------------------------------
# I7: the fake drafter writes its sentence in the target language (code-decided), for all seven
SENTENCE = {
    "en": "Thank you for your message, we are checking the status of your order today.",
    "de": "Vielen Dank für Ihre Nachricht, wir prüfen heute den Status Ihrer Bestellung.",
    "fr": "Merci pour votre message, nous vérifions aujourd'hui l'état de votre commande.",
    "es": "Gracias por su mensaje, hoy revisamos el estado de su pedido.",
    "it": "Grazie per il vostro messaggio, oggi controlliamo lo stato del vostro ordine.",
    "nl": "Hartelijk dank voor uw bericht, wij controleren vandaag de status van uw bestelling.",
    "pt": "Obrigado pela sua mensagem, hoje verificamos o estado da sua encomenda.",
}
BUYER_TEXT = {
    "en": "Hello, where is our order SO-2026-01842? We have been waiting for a week, thank you.",
    "de": "Hallo, wo ist unsere Bestellung SO-2026-01842? Wir warten seit einer Woche, danke.",
    "fr": "Bonjour, où en est notre commande SO-2026-01842 ? Nous attendons la livraison "
    "depuis une semaine.",
    "es": "Hola, ¿dónde está nuestro pedido SO-2026-01842? Llevamos una semana esperando, gracias.",
    "it": "Buongiorno, dov'è il nostro ordine SO-2026-01842? Aspettiamo da una settimana, grazie.",
    "nl": "Hallo, waar is onze bestelling SO-2026-01842? Wij wachten al een week, bedankt.",
    "pt": "Olá, onde está a nossa encomenda SO-2026-01842? Estamos à espera há uma semana, obrigado.",
}
FALLBACK_TEXT = [
    "Hei, missä tilaukseni SO-2026-01842 on? Tarvitsen tiedon toimituksesta "
    "mahdollisimman pian, kiitos.",
    "Hej, var finns vår beställning SO-2026-01842? Vi behöver leveransen så snart som "
    "möjligt, tack.",
]


@pytest.mark.parametrize("code", sorted(SENTENCE))
async def test_the_target_language_of_the_context_follows_the_buyer(
    intake: IntakeEnv, code: str
) -> None:
    run = await drive(
        intake,
        BUYER_TEXT[code],
        language=code,
        translated=None if code == "en" else "Where is our order SO-2026-01842?",
        answers=[say(SENTENCE[code])],
    )
    assert run.context.language == code
    (draft,) = run.drafts  # exactly one draft: the sentence is in the target language
    assert draft["language"] == code


@pytest.mark.parametrize("body", FALLBACK_TEXT)
async def test_a_language_outside_the_seven_falls_back_to_english_and_offers_to_continue(
    intake: IntakeEnv, body: str
) -> None:
    run = await drive(
        intake,
        body,
        language="en",
        translated="Where is our order SO-2026-01842?",
        answers=[say(SENTENCE["en"])],
    )
    assert run.context.language == "en"
    (draft,) = run.drafts
    assert draft["language"] == "en"
    assert "English" in draft["body_text"]  # the fallback reply offers English (code-rendered)


# --- the knowledge base ----------------------------------------------------------------------------
KB_QUESTION = "Under DAP, who pays import VAT in Germany?"


async def test_a_kb_question_gets_chunks_from_code_run_retrieval_never_the_superseded_version(
    intake: IntakeEnv,
) -> None:
    await ingest_kb(intake)
    run = await drive(intake, KB_QUESTION, intent="customs_duties_inquiry", kb=True)
    ctx = run.context
    assert ctx.kbs, "no `[kb:<chunk_id>]` in the context"
    assert any(k.startswith("incoterms-guide:v3:") for k in ctx.kbs)
    assert not any(k.startswith("claims-returns-policy:v4:") for k in ctx.kbs)
    for tag in ctx.kbs:
        after = ctx.text.split(f"[kb:{tag}]", 1)[1].lstrip()
        assert after.startswith("<retrieved_document>"), tag
    # no KB chunk text in the system message: it appears only inside its wrapper, in a user message
    system = system_text(run.requests[-1])
    inner = re.findall(r"<retrieved_document>(.*?)</retrieved_document>", ctx.text, re.DOTALL)
    assert inner and all(body.strip() for body in inner)
    for body in inner:
        assert body.strip() not in system
        assert body.strip() not in outside_wrappers(ctx.text)
    assert (await drafts_if_table(intake, run.ids["ticket_id"]))[0][
        "status"
    ] == "ready"  # sent (M6.3)


async def test_a_question_the_kb_cannot_answer_ends_in_no_grounding_without_a_draft(
    intake: IntakeEnv,
) -> None:
    await ingest_kb(intake)
    reranker = ScriptedReranker({"Antarctica": 0.0})
    run = await drive(
        intake,
        "Do you ship to Antarctica research stations by drone?",
        intent="customs_duties_inquiry",
        kb=reranker,
    )
    assert reranker.calls, "retrieval did not run"
    assert run.requests == []  # the model is never asked without grounding
    assert run.drafts == []  # nothing stored as ready
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "no_grounding")
    assert run.result.review_reason == "no_grounding"
    assert await any_outbound(intake, run.ids["ticket_id"]) == []


async def test_without_a_retrieval_dependency_a_kb_question_is_unavailable_not_ungrounded(
    intake: IntakeEnv,
) -> None:
    run = await drive(intake, KB_QUESTION, intent="customs_duties_inquiry")
    assert run.result.review_reason == "kb_unavailable"
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "kb_unavailable")
    assert run.requests == [] and run.drafts == []


# --- a drafted reply never leaves the ticket triaged (lead ruling, st-09's path) --------------------
async def test_a_not_issued_explanation_is_sent_and_never_leaves_the_ticket_triaged(
    intake: IntakeEnv,
) -> None:
    """The SOP needs more (the certificate of origin is not issued, so `needs_info`), the drafter
    writes a not-issued explanation, the send gate lets it through (L2): the ticket is resolved or
    waits for the customer, never at (triaged, None)."""
    await ingest_kb(intake)

    def explain(c: DraftContext) -> dict[str, Any]:
        text = "The COO is not yet issued; it follows after the vessel has departed."
        ids = [f"kb:{k}" for k in c.kbs]
        return draft_payload([paragraph(s, text, *ids) for s in c.subtasks])

    run = await drive(
        intake,
        "Hello,\n\nPlease send us the certificate of origin for PO NH-4471.\n",
        intent="shipping_docs_request",
        script=[call("get_order", ref=PO), call("list_documents", so_no=SO), FINISH],
        facts={"document_type": "COO"},
        kb=KeywordReranker("certificate of origin", "coo"),
        answers=[explain],
    )
    (draft,) = run.drafts
    # M6.3: at L2 the explanation passes every guard and is SENT; a draft that goes out is not
    # held (it keeps `ready`)
    assert draft["status"] == "ready"
    assert len(await any_outbound(intake, run.ids["ticket_id"])) == 1
    assert run.result.review_reason == "needs_info"
    state = (run.ticket.status, run.ticket.status_reason)
    assert state != ("triaged", None)  # the point of the test: the ticket never stays here
    # M6.3: a sent clarifying question waits for the customer; a sent explanation resolves
    expected = (
        ("awaiting_customer", "needs_info")
        if draft["kind"] == "clarifying_question"
        else ("resolved", None)
    )
    assert state == expected, state
    assert run.path[-3:] == ["send_gate", "send_reply", "update_ticket"], run.path


# --- graph version and in-flight runs --------------------------------------------------------------
async def test_a_pending_1_2_run_is_resumed_under_1_3_without_drafting(intake: IntakeEnv) -> None:
    """In-flight threads of 1.2 resume (adding nodes is safe; new state fields have defaults)."""
    from agent import pipeline

    old = pipeline.GRAPH_VERSION
    pipeline.GRAPH_VERSION = "1.2"
    try:
        run = await drive(intake, STATUS_BODY, mid="old-1")
    finally:
        pipeline.GRAPH_VERSION = old
    control = await drive(intake, STATUS_BODY, mid="new-1")
    assert control.requests and control.drafts  # a run that starts under 1.3 drafts
    assert run.requests == [] and run.drafts == []  # a 1.2 run keeps the 1.2 routes
    assert run.path[-3:] == ["run_sop", "risk_gate", "update_ticket"]
    assert await any_outbound(intake, run.ids["ticket_id"]) == []
