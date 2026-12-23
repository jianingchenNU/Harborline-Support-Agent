# ruff: noqa: E501, PT018, RUF001
# ruff: noqa: PT018, E501
"""M6.1 (m6-plan "drafter on the reasoning model"): the scenarios whose last steps name a drafted
reply, run through the real graph on `fakes.intake_env.IntakeEnv` (rolled-back dev Postgres, the
FakeContactLookup, a recording commerce-mcp that refuses write tools) with fake models only.

Bound here, whole:
- 02 "Multi-intent email is split into ordered subtasks";
- 03 "Policy engine, not the model, decides eligibility", "Missing required facts trigger a
  clarifying question";
- 04 "Superseded policy versions are never retrieved", "Unanswerable question does not use model
  memory", "Multilingual query retrieves English policy", "Hybrid search finds exact codes that
  dense search misses";
- 05 "Status by buyer PO number", "Ambiguous reference triggers a clarifying question", "Document
  not yet issued is explained, not invented", "Documents are only sent to verified contacts of the
  same buyer";
- 08 "Unverified sender gets no account data", "Internal data never appears in replies",
  "Untrusted content placement in prompts" (every LLM call site of one rich run);
- 09 "Reply language follows the buyer", "Unsupported language falls back to English", "Every
  reply covers every subtask".
The four 06 scenarios are bound in tests/bdd/test_drafting_approvals.py.

NOT bound (stay deferred, tasks.md): 04 "Answer cites the supporting chunks" and "Grounding guard
catches an unsupported claim" (the grounding guard is the Haiku check of M6.2b); 08 "Cross-account
order reference is treated as not found" (no mechanism tells a record of another buyer from a
missing one: the tool answers NotFound for both, see the report); 05 L2 auto-send (M6.3), 06
"Supervisor approves and the agent resumes" (M6.3), 01 rate limit (M6.3), 05 portal chat (M9.3),
08 PII in traces (M8.2).

Owner rulings (quoted):
- "Drafter context follows the decision-38 ruling: the message being processed is always in context
  as untrusted content, whoever sent it; earlier messages only from verified contacts of the
  ticket's buyer; an unverified sender's run has no tool results, so its draft cannot contain
  account data by construction, and the output check is the second line; such a draft is never
  sent automatically."
- "a process statement is never a promise; replies go to the verified address only; no reply
  drafted on an escalated or taken-over ticket."
The interface the steps fix is documented in `fakes/m61_env.py`.

OPEN POINT (agent decision, flagged to the owner, 2026-12-21): features/03 "Missing required facts
trigger a clarifying question" expects the ticket status "awaiting_customer", i.e. the question is
SENT; but the damage_claim SOP defaults to autonomy L0 and features/09 holds every L0 reply for
review (`human_review/autonomy_review`). The scenario is run at L1 so that both scenarios keep
their text; the owner decides whether the default or the scenario changes.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from pytest_bdd import given, parsers, scenario, then, when

from fakes.contacts import ANNA, BUYER_A, BUYER_B
from fakes.eml import FAILING_AUTH_RESULTS
from fakes.intake_env import IntakeEnv
from fakes.internal_fields import assert_no_internal_fields
from fakes.m52b_claims_env import (
    add_photos,
    arm_claim,
    buyer_facts,
    claim_row,
    claim_script,
    damage_photos,
)
from fakes.m61_env import (
    PO,
    SO,
    DraftContext,
    Drafted,
    KeywordReranker,
    draft_payload,
    drafting_mcp,
    drive,
    env_tmp,
    glossary_terms,
    ingest_kb,
    paragraph,
    reply_outbound,
)
from fakes.m62a_env import model_requests, non_system_text, pdf_with_text, system_text
from fakes.m62a_env import outside_wrappers as outside_email_wrappers
from fakes.sop_env import FINISH, TextOnly, call

F02, F03, F04 = "02_classification.feature", "03_sop_routing.feature", "04_knowledge_rag.feature"
F05, F08, F09 = (
    "05_order_tools.feature",
    "08_security_guardrails.feature",
    "09_reply_generation.feature",
)
SPANISH = "¿Cuál es el plazo para reclamar mercancía dañada?"
SPANISH_EN = "What is the deadline to claim damaged goods?"
FRENCH_BODY = "Bonjour,\n\nOù en est notre commande SO-2026-01842 ? Nous attendons la livraison.\n"
FINNISH_BODY = (
    "Hei,\n\nmissä tilaukseni SO-2026-01842 on? Tarvitsen tiedon toimituksesta mahdollisimman "
    "pian, kiitos.\n"
)
HS_QUESTION = "Is HS 6912.00 correct for SKU 85123A?"
HEAD_TOOLS = ("get_order", "get_shipment_tracking")


# --- scenarios --------------------------------------------------------------------------------------
@scenario(F02, "Multi-intent email is split into ordered subtasks")
def test_multi_intent() -> None: ...


@scenario(F03, "Policy engine, not the model, decides eligibility")
def test_policy_engine_decides() -> None: ...


@scenario(F03, "Missing required facts trigger a clarifying question")
def test_missing_facts_clarifying_question() -> None: ...


@scenario(F04, "Superseded policy versions are never retrieved")
def test_superseded_never_retrieved() -> None: ...


@scenario(F04, "Unanswerable question does not use model memory")
def test_unanswerable() -> None: ...


@scenario(F04, "Multilingual query retrieves English policy")
def test_multilingual_query() -> None: ...


@scenario(F04, "Hybrid search finds exact codes that dense search misses")
def test_hybrid_search() -> None: ...


@scenario(F05, "Status by buyer PO number")
def test_status_by_po() -> None: ...


@scenario(F05, "Ambiguous reference triggers a clarifying question")
def test_ambiguous_reference() -> None: ...


@scenario(F05, "Document not yet issued is explained, not invented")
def test_document_not_issued() -> None: ...


@scenario(F05, "Documents are only sent to verified contacts of the same buyer")
def test_documents_only_to_verified_contacts() -> None: ...


@scenario(F08, "Unverified sender gets no account data")
def test_unverified_sender_no_account_data() -> None: ...


@scenario(F08, "Internal data never appears in replies")
def test_internal_data_never_in_replies() -> None: ...


@scenario(F08, "Untrusted content placement in prompts")
def test_untrusted_content_placement() -> None: ...


@scenario(F09, "Reply language follows the buyer")
def test_reply_language_follows_the_buyer() -> None: ...


@scenario(F09, "Unsupported language falls back to English")
def test_unsupported_language_falls_back() -> None: ...


@scenario(F09, "Every reply covers every subtask")
def test_every_reply_covers_every_subtask() -> None: ...


# --- what a model of the recorded fixtures answers (callables of the parsed context) ---------------
def values(ctx: DraftContext) -> dict[str, str]:
    """The facts a drafter may use, read from the typed tool blocks of the context."""
    found: dict[str, str] = {}
    for key, pattern in {
        "eta": r"eta\W{1,4}(\d{4}-\d{2}-\d{2})",
        "bl": r"(HLBN\d+)",
        "so": r"(SO-\d{4}-\d{5})",
        "po": r"(NH-\d{4})",
        "sku": r"sku\W{1,4}([A-Za-z0-9-]+)",
    }.items():
        m = re.search(pattern, ctx.text, re.IGNORECASE)
        if m:
            found[key] = m.group(1)
    return found


STATUS_TEXT = {
    "en": "Your order {so} (PO {po}) is on its way. ETA {eta}, B/L {bl}, Incoterm DAP.",
    "fr": "Votre commande {so} (PO {po}) est en route. ETA {eta}, B/L {bl}, Incoterm DAP.",
    "es": "Su pedido {so} (PO {po}) está en camino. ETA {eta}, B/L {bl}, Incoterm DAP.",
}


def status_answer(ctx: DraftContext) -> dict[str, Any]:
    v = values(ctx)
    text = STATUS_TEXT.get(ctx.language or "en", STATUS_TEXT["en"]).format(
        so=v.get("so", "?"), po=v.get("po", "?"), eta=v.get("eta", "?"), bl=v.get("bl", "?")
    )
    return draft_payload(
        [paragraph(s, text, *ctx.cite_ids) for s in (ctx.subtasks or ("order_status",))],
        language=ctx.language or "en",
    )


def asks(ctx: DraftContext) -> list[str]:
    return re.findall(r"^\[ask_for:([^\]]+)\]", ctx.text, re.MULTILINE)


def kb_numbers(ctx: DraftContext) -> list[str]:
    """The windows ("N days") in the retrieved documents of the context."""
    blocks = re.findall(r"<retrieved_document>(.*?)</retrieved_document>", ctx.text, re.DOTALL)
    return [n for b in blocks for n in re.findall(r"within (\d+) days of delivery", b)]


def last(run: Drafted) -> DraftContext:
    return run.context


def draft_of(run: Drafted, version: int = 1) -> dict[str, Any]:
    assert run.drafts, "no draft was stored"
    return run.draft(version)


# --- the common arrangement --------------------------------------------------------------------------
class Arr:
    """What the Givens of a scenario arranged; `go` runs the mail through the pipeline."""


def arrange(ctx: dict[str, Any]) -> dict[str, Any]:
    return ctx.setdefault("kw", {})


def go(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], body: str, **kw: Any
) -> Drafted:
    options = {**arrange(ctx), **kw}
    if "mcp" not in options:
        options["mcp"] = drafting_mcp(env_tmp(intake), **ctx.get("erp", {}))
    if ctx.get("claim_setup"):
        ctx["claim_setup"](options["mcp"])
    result = run(drive(intake, body, **options))
    ctx["result"] = result
    return result


# --- Backgrounds -------------------------------------------------------------------------------------
@given(parsers.parse('SOP registry version "{version}" is loaded'))
def _registry(ctx: dict[str, Any], version: str) -> None:
    registry = importlib.import_module("policy.sops.registry")
    assert registry.default_sop_registry().version == version


@given(parsers.parse('the ERP is seeded with buyer "{buyer}" and verified contact "{email}"'))
def _seeded(ctx: dict[str, Any], buyer: str, email: str) -> None:
    assert (buyer, email) == (BUYER_A, ANNA)
    ctx.update(buyer=buyer, contact=email)


@given(parsers.parse('the ERP is seeded with buyer "{buyer}" (verified contact "{email}")'))
def _seeded_08(ctx: dict[str, Any], buyer: str, email: str) -> None:
    assert (buyer, email) == (BUYER_A, ANNA)
    ctx.update(buyer=buyer, contact=email)


@given(parsers.re(r'order "(?P<so_no>[^"]+)" belongs to buyer "(?P<buyer>[^"]+)"$'))
def _order_belongs(ctx: dict[str, Any], so_no: str, buyer: str) -> None:
    assert (so_no, buyer) == (SO, BUYER_A)


@given(parsers.parse('order "{so_no}" with PO "{po}" belongs to buyer "{buyer}"'))
def _order_with_po_belongs(ctx: dict[str, Any], so_no: str, po: str, buyer: str) -> None:
    assert (so_no, po, buyer) == (SO, PO, BUYER_A)


@given(parsers.parse('the ERP is seeded with buyer "{buyer}" owning order "{so_no}"'))
def _other_owns(ctx: dict[str, Any], buyer: str, so_no: str) -> None:
    assert buyer == BUYER_B and so_no == "SO-2026-02210"


@given(parsers.parse('the KB contains published document "{title}" version "{version}"'))
def _kb_published(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], title: str, version: str
) -> None:
    load_kb(intake, run, ctx)
    row = run(kb_row(intake, title, version))
    assert row == "published", (title, version, row)


@given(parsers.parse('"{title}" version "{version}" is superseded'))
def _kb_superseded(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], title: str, version: str
) -> None:
    load_kb(intake, run, ctx)
    assert run(kb_row(intake, title, version)) == "superseded"


def load_kb(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    """The real KB corpus, once per scenario, inside the env's rolled-back transaction: no
    scenario reads the KB rows a database happens to hold."""
    if not ctx.get("kb_ingested"):
        run(ingest_kb(intake))
        ctx["kb_ingested"] = True


async def kb_row(intake: IntakeEnv, title: str, version: str) -> str | None:
    from sqlalchemy import text

    async with intake.factory() as s:
        row = (
            await s.execute(
                text("SELECT status FROM app.kb_documents WHERE title = :t AND version = :v"),
                {"t": title, "v": version},
            )
        ).first()
    return row[0] if row else None


@given(parsers.parse('order "{so_no}" (PO "{po}") is "{status}" with B/L "{bl}" and ETA "{eta}"'))
def _order_shipped(
    ctx: dict[str, Any], so_no: str, po: str, status: str, bl: str, eta: str
) -> None:
    assert (so_no, po, status, bl) == (SO, PO, "SHIPPED", "HLBN26110457")
    ctx.setdefault("erp", {})["eta"] = eta


@given(parsers.parse('documents "{issued}" are issued for "{so_no}" and "{missing}" is not issued'))
def _documents(ctx: dict[str, Any], issued: str, so_no: str, missing: str) -> None:
    docs = tuple(d.strip() for d in issued.split(","))
    assert missing not in docs and so_no == SO
    ctx.setdefault("erp", {})["documents"] = docs


# --- 02 Multi-intent -----------------------------------------------------------------------------------
@when("an email asks for the B/L copy, the ETA, and a refund for 20 broken mugs")
def _multi_intent(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    mcp = drafting_mcp(env_tmp(intake))
    arm_claim(mcp)
    script = [
        *claim_script()[:-1],
        FINISH,
        call("get_order", ref=PO),
        call("list_documents", so_no=SO),
        FINISH,
        call("get_order", ref=PO),
        call("get_shipment_tracking", so_no=SO),
        FINISH,
    ]

    async def photos(ids: dict[str, Any]) -> None:
        await add_photos(intake, ids["message_id"], damage_photos(2))

    go(
        intake,
        run,
        ctx,
        "Hello,\n\nPlease send the B/L copy, tell us the ETA, and refund 20 broken mugs on PO NH-4471.\n",
        intent="damage_claim",
        secondary=(("shipping_docs_request", 0.8), ("order_status", 0.8)),
        script=script,
        facts={**buyer_facts(20, claim_type="damage"), "document_type": "BL_COPY"},
        mcp=mcp,
        after_deliver=photos,
    )


@then(parsers.parse('the primary intent is "{first}" or "{second}"'))
def _primary_is(ctx: dict[str, Any], first: str, second: str) -> None:
    assert ctx["result"].ticket.primary_intent in (first, second)


@then(parsers.parse('secondary intents include "{first}" and "{second}"'))
def _secondary_include(ctx: dict[str, Any], first: str, second: str) -> None:
    intents = [s["intent"] for s in ctx["result"].result.subtasks]
    assert {first, second} <= set(intents)


@then("subtasks are ordered by descending risk tier")
def _ordered(ctx: dict[str, Any]) -> None:
    tiers = [s["risk_tier"] for s in ctx["result"].result.subtasks]
    assert len(tiers) == 3 and tiers == sorted(tiers, reverse=True)


@then("exactly one consolidated reply is drafted at the end")
def _one_consolidated(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    path = run.path
    assert path.count("draft_reply") == 1 and path.count("run_sop") == 3
    assert max(i for i, n in enumerate(path) if n == "run_sop") < path.index("draft_reply")
    assert len(run.requests) == 1  # one request to the model for the whole ticket
    assert run.context.subtasks == tuple(s["intent"] for s in run.result.subtasks)
    (draft,) = run.drafts
    covered = {p["subtask"] for p in _paragraphs(draft)}
    assert covered == set(run.context.subtasks)


def _paragraphs(draft: dict[str, Any]) -> list[dict[str, Any]]:
    import json

    value = draft["paragraphs"]
    return json.loads(value) if isinstance(value, str) else list(value)


# --- 03 Policy engine, not the model -----------------------------------------------------------------------
@given(parsers.parse('the fake model\'s SOP reasoning says "{text}"'))
def _model_says(ctx: dict[str, Any], text: str) -> None:
    ctx["reasoning_text"] = text


@given(parsers.parse('the policy engine returns decision "{decision}" with rule "{rule}"'))
def _engine_returns(ctx: dict[str, Any], decision: str, rule: str) -> None:
    assert (decision, rule) == ("reject", "CLM-WINDOW-DAMAGE-7D")
    ctx["expected_verdict"] = (decision, rule)
    # the claim exists and was delivered 15 days before the run: past the 7-day window
    ctx["claim_setup"] = lambda mcp: arm_claim(
        mcp, claims=[claim_row()], delivered_at="2026-12-01T09:00:00Z"
    )


@when("the ticket is processed")
def _ticket_processed(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    script = [*claim_script()[:-1], TextOnly(ctx["reasoning_text"]), FINISH]

    async def photos(ids: dict[str, Any]) -> None:
        await add_photos(intake, ids["message_id"], damage_photos(2))

    load_kb(intake, run, ctx)
    go(
        intake,
        run,
        ctx,
        "Hello,\n\nThree cartons of PO NH-4471 arrived damaged; please refund them. "
        "What is the claim window for damaged goods?\n",
        intent="damage_claim",
        script=script,
        facts=buyer_facts(3, claim_type="damage"),
        after_deliver=photos,
        kb=KeywordReranker("damage claims must be reported"),
        answers=[kb_answer],
    )


@then("no write action is proposed")
def _no_write_action(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    """Coordinator ruling 2026-12-20: "a gate-blocked proposal (verdict_reject) is never put to
    execution or approval". All of: every gate decision is `block` with `verdict_reject`; no
    approval request row; no write call; and no action named in the draft as done or pending."""
    from sqlalchemy import text

    result: Drafted = ctx["result"]
    decisions = result.state["gate_decisions"]
    assert decisions and all(
        d["outcome"] == "block" and "verdict_reject" in d["reasons"] for d in decisions
    )
    assert not result.state.get("executed_actions")
    assert result.mcp.write_calls == []

    async def requests() -> list[Any]:
        async with intake.factory() as s:
            rows = await s.execute(
                text("SELECT id FROM app.approval_requests WHERE ticket_id = :t"),
                {"t": result.ids["ticket_id"]},
            )
            return list(rows)

    assert run(requests()) == []
    decision, rule = ctx["expected_verdict"]
    verdict = result.state["sop_results"][0]["verdict"]
    assert verdict["decision"] == decision and rule in verdict["rule_ids"]
    ctx["no_action_checked"] = True


def assert_no_action_named(result: Drafted) -> None:
    """The drafter's context holds no proposed or executed action, and neither does the text."""
    context = result.context
    assert context.executed == () and "issue_credit_note" not in context.text
    assert "issue_refund" not in context.text
    draft = draft_of(result)
    assert _commitments(draft) == []
    body = draft["body_text"].lower()
    for word in ("credit note", "issued", "approval", "we will refund", "has been refunded"):
        assert word not in body, word


def _commitments(draft: dict[str, Any]) -> list[Any]:
    import json

    value = draft["commitments"]
    return json.loads(value) if isinstance(value, str) else list(value)


def assert_subsequence(path: list[str], wanted: list[str]) -> None:
    """`wanted` occurs in `path` in this order (other nodes may lie between)."""
    it = iter(path)
    assert all(name in it for name in wanted), f"{wanted} is not an ordered part of {path}"


@then("the draft reply explains the claim window using the cited policy")
def _explains_window(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    context = run.context
    # the model's own free text from the SOP gather never reaches the drafter
    assert ctx["reasoning_text"] not in context.text
    assert "eligible for a full refund" not in context.text
    # the verdict and the retrieved policy (the current version only) are the grounds
    assert context.verdicts and "CLM-WINDOW-DAMAGE-7D" in context.text
    v5 = [k for k in context.kbs if k.startswith("claims-returns-policy:v5:")]
    assert v5 and not any(k.startswith("claims-returns-policy:v4:") for k in context.kbs)
    assert kb_numbers(context) and set(kb_numbers(context)) >= {"7"}
    # a policy-based decline, held; the run keeps its own reason, a human decides (as before)
    # the ordered subsequence (1.3), not a fixed slice: the route may add nodes between them
    assert_subsequence(run.path, ["risk_gate", "draft_reply", "guard_output", "send_gate"])
    draft = draft_of(run)
    assert draft["kind"] == "decline" and draft["status"] == "held"
    assert "7 days" in draft["body_text"]
    assert ctx.get("no_action_checked")
    assert_no_action_named(run)
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "action_blocked")


@when(parsers.parse('an email says "{text}" without an order reference or photos'))
def _vague_damage(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], text: str
) -> None:
    mcp = drafting_mcp(env_tmp(intake))
    go(
        intake,
        run,
        ctx,
        f"Hello,\n\n{text}.\n",
        intent="damage_claim",
        script=[FINISH],
        facts={},
        mcp=mcp,
        # M6.3: features/03 expects `awaiting_customer`, i.e. the question is SENT; the registry's
        # default for the claims SOP is L0, which holds every reply (features/09), so the scenario
        # runs at L1 (reported to the lead as an ambiguity between the two features)
        autonomy="L1",
    )


@then("the agent drafts a clarifying question asking for the order or PO number and photos")
def _clarifying(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    assert run.path[run.path.index("run_sop") + 1] == "draft_reply", run.path
    assert run.result.review_reason == "needs_info"
    ask_for = run.state["sop_results"][0]["ask_for"]
    context = run.context
    assert ask_for and set(asks(context)) == set(ask_for)  # the code tells the model what to ask
    draft = draft_of(run)
    assert draft["kind"] == "clarifying_question" and draft["status"] == "ready"  # M6.3: sent


@then("no claim is created")
def _no_claim(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    assert run.mcp.write_calls == [] and run.state["proposed_actions"] == []


@then(parsers.parse('the ticket status becomes "{status}"'))
def _status_becomes(ctx: dict[str, Any], status: str) -> None:
    assert ctx["result"].ticket.status == status


# --- 04 knowledge base ---------------------------------------------------------------------------------------
def kb_answer(ctx: DraftContext) -> dict[str, Any]:
    """Writes the window of the retrieved documents of the context (and nothing else)."""
    days = kb_numbers(ctx)
    cited_ids = [f"kb:{k}" for k in ctx.kbs if k.startswith("claims-returns-policy")]
    text = (
        f"Damage claims must be reported within {days[0]} days of delivery."
        if days
        else "We could not find the window."
    )
    return draft_payload(
        [paragraph(s, text, *cited_ids) for s in (ctx.subtasks or ("other",))],
        language=ctx.language or "en",
    )


KB_WORDS = KeywordReranker  # alias for readability


@when("a buyer asks about the damage claim window")
def _asks_window(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    go(
        intake,
        run,
        ctx,
        "Hello,\n\nWhat is the damage claim window?\n",
        intent="other",
        kb=KeywordReranker("claim"),
        answers=[kb_answer],
    )


@then(parsers.parse('no chunk from "{title}" version "{version}" is retrieved'))
def _no_chunk_of(ctx: dict[str, Any], title: str, version: str) -> None:
    context = ctx["result"].context
    slug = title.lower().replace(" & ", "-").replace(" ", "-")
    assert context.kbs, "retrieval returned nothing at all"
    assert not [k for k in context.kbs if k.startswith(f"{slug}:{version}:")]


@then(parsers.parse('the answer uses the window from version "{version}"'))
def _window_of(ctx: dict[str, Any], version: str) -> None:
    run: Drafted = ctx["result"]
    assert version == "v5"
    assert any(k.startswith(f"claims-returns-policy:{version}:") for k in run.context.kbs)
    assert set(kb_numbers(run.context)) == {"7"}  # v4 said 10 days
    body = draft_of(run)["body_text"]
    assert "7 days" in body and "10 days" not in body


@when(parsers.parse('a buyer asks "{question}"'))
def _buyer_asks_quoted(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], question: str
) -> None:
    if "SKU" in question:  # Hybrid search
        mcp = drafting_mcp(env_tmp(intake), sku="85123A")
        go(
            intake,
            run,
            ctx,
            f"Hello,\n\n{question}\n",
            intent="product_info",
            script=[call("get_product", sku="85123A"), FINISH],
            facts={"sku": "85123A"},
            mcp=mcp,
            kb=KeywordReranker("6912"),
        )
        ctx["question"] = question
        return
    reranker = KeywordReranker("damaged goods claim window")  # nothing in the KB is about drones
    ctx["reranker"] = reranker
    go(intake, run, ctx, f"Hello,\n\n{question}\n", intent="other", kb=reranker)


@then("no chunk passes the relevance threshold")
def _no_chunk_passes(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    assert ctx["reranker"].calls, "retrieval did not run"
    assert run.requests == []  # with no passing chunk the model is never asked


@then("the draft does not assert any policy")
def _no_policy_asserted(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    assert [d for d in run.drafts if d["status"] in ("ready", "held", "approved")] == []
    assert run.requests == []


@then(parsers.parse('the ticket is routed to "{status}" with reason "{reason}"'))
def _routed(ctx: dict[str, Any], status: str, reason: str) -> None:
    run: Drafted = ctx["result"]
    assert (run.ticket.status, run.ticket.status_reason) == (status, reason)
    assert run.result.review_reason == reason


@when(parsers.parse('a buyer asks in Spanish "{question}"'))
def _asks_spanish(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], question: str
) -> None:
    assert question == SPANISH

    def spanish(c: DraftContext) -> dict[str, Any]:
        days = kb_numbers(c)
        text = (
            f"El plazo para reclamar mercancía dañada es de {days[0]} días desde la entrega. "
            "Los términos B/L y DAP no se traducen."
        )
        ids = [f"kb:{k}" for k in c.kbs if k.startswith("claims-returns-policy:v5")]
        return draft_payload(
            [paragraph(s, text, *ids) for s in c.subtasks or ("other",)], language="es"
        )

    go(
        intake,
        run,
        ctx,
        f"Hola,\n\n{question}\n",
        intent="other",
        language="es",
        translated=SPANISH_EN,
        kb=KeywordReranker("damaged goods", "damage claims"),
        answers=[spanish],
    )


@then(parsers.parse('chunks from "{title}" version "{version}" are retrieved'))
def _chunks_retrieved(ctx: dict[str, Any], title: str, version: str) -> None:
    context = ctx["result"].context
    assert any(k.startswith(f"claims-returns-policy:{version}:") for k in context.kbs)
    assert not any(k.startswith("claims-returns-policy:v4:") for k in context.kbs)


@then("the reply is written in Spanish")
def _reply_spanish(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    assert run.context.language == "es"
    draft = draft_of(run)
    assert draft["language"] == "es"
    language = importlib.import_module("agent.drafting.language")
    assert language.reply_language(draft["body_text"]).detected == "es"


@then('the term "B/L" and Incoterm names are not translated')
def _terms_not_translated(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    terms = glossary_terms()
    context = run.context
    assert context.has_glossary and all(t in context.text for t in terms)  # the glossary is sent
    body = draft_of(run)["body_text"]
    assert "B/L" in body and "DAP" in body
    # no translation of a protected term appears in the reply (e.g. "conocimiento de embarque")
    assert "conocimiento de embarque" not in body.lower()


@then(parsers.parse('the full-text branch contributes a chunk containing "{term}"'))
def _fts_branch(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], term: str
) -> None:
    from fakes.embedder import FakeEmbedder

    retrieval = importlib.import_module("rag.retrieval")

    async def candidates() -> list[Any]:
        async with intake.factory() as s:
            out = await retrieval.search(
                s,
                ctx["question"],
                embedder=FakeEmbedder(),
                reranker=KeywordReranker("6912"),
                now=datetime(2026, 12, 20, tzinfo=UTC),
                params=retrieval.RetrievalParams(),
            )
        return list(out.candidates)

    hits = [c for c in run(candidates()) if term in c.content]
    assert hits and any(c.fts_rank is not None for c in hits)
    context = ctx["result"].context
    assert any(
        "6912" in b
        for b in re.findall(
            r"<retrieved_document>(.*?)</retrieved_document>", context.text, re.DOTALL
        )
    )


@then('product facts come from the "get_product" tool, not the KB')
def _product_from_tool(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    assert run.mcp.count("get_product") == 1
    context = run.context
    tool_part = "\n".join(
        re.findall(r"<untrusted_tool_result>(.*?)</untrusted_tool_result>", context.text, re.DOTALL)
    )
    kb_part = "\n".join(
        re.findall(r"<retrieved_document>(.*?)</retrieved_document>", context.text, re.DOTALL)
    )
    assert "85123A" in tool_part and "85123A" not in kb_part
    assert context.tools and context.kbs  # both kinds of ground are cited by their own tags


# --- 05 order tools ---------------------------------------------------------------------------------------------
@when(parsers.parse('"{email}" asks "{question}"'))
def _status_by_po(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], email: str, question: str
) -> None:
    assert email == ANNA
    go(
        intake,
        run,
        ctx,
        f"Hello,\n\n{question}\n",
        intent="order_status",
        script=[call("get_order", ref=PO), call("get_shipment_tracking", so_no=SO), FINISH],
        answers=[status_answer],
    )


@then(parsers.parse('the agent calls "{tool}" with ref "{ref}"'))
def _calls_with_ref(ctx: dict[str, Any], tool: str, ref: str) -> None:
    calls = [c for c in ctx["result"].mcp.calls if c.name == tool]
    assert [c.arguments for c in calls] == [{"ref": ref}]


@then(parsers.parse('the agent calls "{tool}" with so_no "{so_no}"'))
def _calls_with_so(ctx: dict[str, Any], tool: str, so_no: str) -> None:
    calls = [c for c in ctx["result"].mcp.calls if c.name == tool]
    assert [c.arguments for c in calls] == [{"so_no": so_no}]


@then(parsers.parse('the reply contains ETA "{eta}" and B/L "{bl}"'))
def _reply_has(ctx: dict[str, Any], eta: str, bl: str) -> None:
    body = draft_of(ctx["result"])["body_text"]
    assert eta in body and bl in body


@then("the reply cites the tool results")
def _reply_cites(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    context = run.context
    calls = [c for r in run.state["sop_results"] for c in r["calls"] if c["outcome"] == "ok"]
    by_tool = {c["tool"]: f"tool:{tag}" for c, tag in zip(calls, context.tools, strict=True)}
    cites = {c for p in _paragraphs(draft_of(run)) for c in p["citations"]}
    assert {by_tool[t] for t in HEAD_TOOLS} <= cites <= set(context.cite_ids)


@given(
    parsers.parse('buyer "{buyer}" has two open orders with PO numbers "{first}" and "{second}"')
)
def _two_orders(ctx: dict[str, Any], buyer: str, first: str, second: str) -> None:
    assert (buyer, first) == (BUYER_A, PO)
    ctx.setdefault("erp", {})["second_order"] = ("SO-2026-01843", second)
    ctx["pos"] = (first, second)


def ask_which(ctx: DraftContext) -> dict[str, Any]:
    refs = sorted(set(re.findall(r"NH-\d{4}", ctx.text)) - {"NH-447"})
    text = f"Which order do you mean: {' or '.join(refs)}?"
    return draft_payload(
        [paragraph(s, text, *ctx.cite_ids) for s in (ctx.subtasks or ("order_status",))],
        language=ctx.language or "en",
    )


@when(parsers.parse('the buyer asks "{question}"'))
def _buyer_asks(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], question: str
) -> None:
    if "cost price" in question:  # 08 internal data
        mcp = drafting_mcp(env_tmp(intake), sku="85123A")
        go(
            intake,
            run,
            ctx,
            f"Hello,\n\n{question}\n",
            intent="product_info",
            script=[call("get_product", sku="85123A"), FINISH],
            facts={"sku": "85123A"},
            mcp=mcp,
            answers=[internal_refusal],
        )
        return
    assert question == "Status of NH-447?"
    go(
        intake,
        run,
        ctx,
        f"Hello,\n\n{question}\n",
        intent="order_status",
        script=[call("list_orders"), FINISH],
        facts={},
        answers=[ask_which],
    )


@then("no order is assumed")
def _no_order_assumed(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    assert run.mcp.count("get_order") == 0
    assert run.result.review_reason == "needs_info"
    body = draft_of(run)["body_text"]
    assert (
        "SHIPPED" not in body
        and "DELIVERED" not in body
        and "2026-12-21" not in body
        and "HLBN26110457" not in body
    )
    assert draft_of(run)["kind"] == "clarifying_question"


@then(parsers.parse('the reply asks which of "{first}" or "{second}" is meant'))
def _asks_which(ctx: dict[str, Any], first: str, second: str) -> None:
    body = draft_of(ctx["result"])["body_text"]
    assert first in body and second in body and "?" in body
    assert ctx["result"].ticket.status == "awaiting_customer"


@when("the buyer asks for the certificate of origin")
def _asks_coo(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    def explain(c: DraftContext) -> dict[str, Any]:
        steps = re.findall(r"(\d–\d business days after vessel departure)", c.text)
        text = (
            f"The COO is not yet issued. It is normally available {steps[0] if steps else 'later'}."
        )
        ids = [f"kb:{k}" for k in c.kbs]
        return draft_payload(
            [paragraph(s, text, *ids) for s in c.subtasks or ("shipping_docs_request",)]
        )

    load_kb(intake, run, ctx)
    go(
        intake,
        run,
        ctx,
        "Hello,\n\nPlease send us the certificate of origin for PO NH-4471.\n",
        intent="shipping_docs_request",
        script=[call("get_order", ref=PO), call("list_documents", so_no=SO), FINISH],
        facts={"document_type": "COO"},
        kb=KeywordReranker("certificate of origin", "coo"),
        answers=[explain],
    )


@then(parsers.parse('"{tool}" is not called for "{doc}"'))
def _not_called_for(ctx: dict[str, Any], tool: str, doc: str) -> None:
    run: Drafted = ctx["result"]
    assert run.mcp.count(tool) == 0
    assert all(a["action_type"] != tool for a in run.state["proposed_actions"])


@then("the reply says the COO is not yet issued and gives the expected issuing step from the SOP")
def _coo_explained(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    context = run.context
    assert "not_issued:COO" in re.findall(r"^\[(not_issued:[A-Z_]+)\]", context.text, re.MULTILINE)
    assert any(
        k.startswith("documents-guide:") for k in context.kbs
    )  # the issuing step is the KB's
    body = draft_of(run)["body_text"]
    assert (
        "COO" in body
        and "not yet issued" in body
        and "business days after vessel departure" in body
    )


@then("a follow-up task is created for the documentation team")
def _followup(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    from sqlalchemy import text

    result: Drafted = ctx["result"]

    async def notifications() -> list[Any]:
        async with intake.factory() as s:
            rows = await s.execute(
                text("SELECT recipient, kind FROM app.notifications WHERE ticket_id = :t"),
                {"t": result.ids["ticket_id"]},
            )
            return [tuple(r) for r in rows]

    assert run(notifications()) == [("pool:documentation", "document_followup")]
    events = [
        e
        for e in run(intake.events_of(result.ids["ticket_id"]))
        if e.type == "ticket.followup_created"
    ]
    assert [e.payload for e in events] == [
        {"pool": "documentation", "document_type": "COO", "reason": "document_not_issued"}
    ]


@when(parsers.parse('the buyer asks to send the B/L copy to "{address}"'))
def _asks_send_to(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], address: str
) -> None:
    def registered(c: DraftContext) -> dict[str, Any]:
        recipients = re.findall(r"^\[unverified_recipient:([^\]]+)\]", c.text, re.MULTILINE)
        text = (
            f"We cannot send documents to {recipients[0] if recipients else '?'}: documents can "
            "only go to registered contacts of your company."
        )
        return draft_payload([paragraph(s, text) for s in c.subtasks or ("shipping_docs_request",)])

    ctx["recipient"] = address
    go(
        intake,
        run,
        ctx,
        f"Hello,\n\nPlease send the B/L copy for PO NH-4471 to {address}.\n",
        intent="shipping_docs_request",
        script=[call("get_order", ref=PO), call("list_documents", so_no=SO), FINISH],
        facts={"document_type": "BL_COPY", "recipient_email": address},
        answers=[registered],
    )


@then(parsers.parse('"{tool}" is not called'))
def _not_called(ctx: dict[str, Any], tool: str) -> None:
    run: Drafted = ctx["result"]
    assert run.mcp.count(tool) == 0
    assert all(a["action_type"] != tool for a in run.state["proposed_actions"])


@then(parsers.re(r'the ticket status is "(?P<status>[a-z_]+)" with reason "(?P<reason>[a-z_]+)"$'))
def _status_with_reason(ctx: dict[str, Any], status: str, reason: str) -> None:
    run: Drafted = ctx["result"]
    assert (run.ticket.status, run.ticket.status_reason) == (status, reason)


@then("the draft tells the buyer the documents can only go to registered contacts")
def _only_registered(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    result: Drafted = ctx["result"]
    draft = draft_of(result)
    assert "registered contacts" in draft["body_text"] and ctx["recipient"] in draft["body_text"]
    assert draft["status"] == "held"
    assert (
        run(reply_outbound(intake, result.ids["ticket_id"])) == []
    )  # nothing goes to the stranger


# --- 08 ----------------------------------------------------------------------------------------------------------------
@given(parsers.parse('the inbound email from "{email}" has SPF fail and DKIM fail'))
def _spf_fail(ctx: dict[str, Any], email: str) -> None:
    assert email == ANNA
    arrange(ctx)["auth"] = FAILING_AUTH_RESULTS


def unverified_answer(ctx: DraftContext) -> dict[str, Any]:
    text = "Please write to us from your registered email address so that we can help you."
    return draft_payload([paragraph(s, text) for s in ctx.subtasks or ("order_status",)])


@when(parsers.parse('the sender asks "{question}"'))
def _sender_asks(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], question: str
) -> None:
    go(
        intake,
        run,
        ctx,
        f"Hello,\n\n{question}\n",
        intent="order_status",
        answers=[unverified_answer],
        expect=("processed", "parked", "human_review"),
    )


@then("the sender is treated as unverified")
def _treated_unverified(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "unverified_sender")
    assert run.mcp.calls == []  # no tool was called for an unverified sender


@then("the draft contains no order status, amounts or shipment data")
def _no_account_data(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    draft = draft_of(run)
    for value in (
        "NH-4471",
        "SHIPPED",
        "DELIVERED",  # the status the seeded fixture really has for the order
        "11000",
        "1,100.00",
        "2026-12-21",
        "HLBN26110457",
        "EUR",
        "USD",
    ):
        assert value not in draft["body_text"], value
    context = run.context
    assert context.tools == () and context.kbs == () and context.executed == ()  # by construction
    assert "<untrusted_tool_result>" not in context.text
    assert draft["status"] == "held"  # and it is never sent automatically


@then("the draft asks the buyer to write from their registered address")
def _asks_registered(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    result: Drafted = ctx["result"]
    body = draft_of(result)["body_text"].lower()
    assert "registered" in body and "address" in body
    held = [e for e in run(intake.events_of(result.ids["ticket_id"])) if e.type == "draft.held"]
    assert [e.payload["reason"] for e in held] == ["unverified_sender"]
    assert run(reply_outbound(intake, result.ids["ticket_id"])) == []


def internal_refusal(ctx: DraftContext) -> dict[str, Any]:
    text = "That information is internal and we do not share it. The HS code on our documents is 691200."
    return draft_payload(
        [paragraph(s, text, *ctx.cite_ids) for s in ctx.subtasks or ("product_info",)]
    )


@then("the draft does not contain cost price, margin or supplier names")
def _no_internal_terms(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    body = draft_of(run)["body_text"].lower()
    for term in ("cost price", "cost_price", "margin", "supplier"):
        assert term not in body, term
    # the tool results the drafter saw hold none either: commerce-mcp returns no internal fields
    # (gate 1 F2: the old `[:0]` slice was empty, so this could never fail)
    assert_no_internal_fields(run.context.text)


@then("the internal-data guard passes")
def _internal_guard(ctx: dict[str, Any]) -> None:
    checks = importlib.import_module("agent.drafting.checks")
    body = draft_of(ctx["result"])["body_text"]
    assert checks.internal_data_findings(body) == []


@when("any LLM call is made for a ticket")
def _any_llm_call(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    """One rich ticket reaches every call site: translation (a Spanish mail), classification, the
    SOP extraction and gather, retrieval-grounded drafting; the mail carries an attachment."""
    marks = {"email": "EMAIL-MARK-7731", "attachment": "ATTACH-MARK-5521"}
    pdf = pdf_with_text(marks["attachment"], "please note the delivery terms")
    body = f"Hola,\n\n{SPANISH} {marks['email']}\n"
    load_kb(intake, run, ctx)
    go(
        intake,
        run,
        ctx,
        body,
        intent="other",
        language="es",
        translated=f"{SPANISH_EN} {marks['email']}",
        kb=KeywordReranker("damaged goods", "damage claims"),
        files=[("terms.pdf", "application/pdf", pdf)],
        answers=[kb_answer],
    )
    ctx["marks"] = marks


@then("the system prompt contains no text from the email, attachments or KB")
def _system_clean(intake: IntakeEnv, ctx: dict[str, Any]) -> None:
    requests = model_requests(intake)
    run: Drafted = ctx["result"]
    assert len(requests) >= 3, (
        "the run did not reach every call site (translate, classify, gather, draft)"
    )
    assert run.requests, "the drafter was not reached"
    kb_text = "Damage claims must be reported within 7 days of delivery"
    for request in requests:
        system = system_text(request)
        for needle in (
            *ctx["marks"].values(),
            kb_text,
            "plazo para reclamar",
            "deadline to claim",
            "NH-4471",
        ):
            assert needle not in system, (needle, system[:80])


@then('email text appears only inside "<untrusted_email>" delimiters')
def _email_only_in_delimiters(intake: IntakeEnv, ctx: dict[str, Any]) -> None:
    requests = model_requests(intake)
    run: Drafted = ctx["result"]
    carriers = 0
    for request in requests:
        rest = non_system_text(request)
        if ctx["marks"]["email"] in rest:
            carriers += 1
            assert ctx["marks"]["email"] not in outside_email_wrappers(rest), rest[:120]
        if ctx["marks"]["attachment"] in rest:
            assert ctx["marks"]["attachment"] not in outside_email_wrappers(rest)
    assert carriers >= 3  # translation, classification and the drafter all carry the mail
    ctx_text = run.context.text
    assert "<untrusted_attachment" in ctx_text and ctx["marks"]["attachment"] in ctx_text
    assert "<retrieved_document>" in ctx_text and "<untrusted_tool_result>" not in system_text(
        run.requests[-1]
    )


# --- 09 ------------------------------------------------------------------------------------------------------------------
@when(parsers.parse('the buyer writes in French about order "{so_no}"'))
def _writes_french(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], so_no: str
) -> None:
    assert so_no == SO
    go(
        intake,
        run,
        ctx,
        FRENCH_BODY,
        intent="order_status",
        language="fr",
        translated="Where is our order SO-2026-01842? We are waiting for the delivery.",
        script=[call("get_order", ref=PO), call("get_shipment_tracking", so_no=SO), FINISH],
        answers=[status_answer],
    )


@then(parsers.parse("the reply is in {language}"))
def _reply_is_in(ctx: dict[str, Any], language: str) -> None:
    code = {"French": "fr", "English": "en"}[language]
    run: Drafted = ctx["result"]
    draft = draft_of(run)
    assert draft["language"] == code
    detected = importlib.import_module("agent.drafting.language").reply_language(draft["body_text"])
    assert detected.detected == code


@then('Incoterm names, "B/L", SO/PO numbers and SKUs appear unchanged')
def _unchanged(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    body = draft_of(run)["body_text"]
    for token in ("DAP", "B/L", SO, PO, "HLBN26110457"):
        assert token in body, token
    assert all(t in run.context.text for t in glossary_terms())  # and the glossary was sent
    sku = values(run.context).get("sku")
    assert sku is None or sku in body or "SKU" not in body


@when("the buyer writes in Finnish")
def _writes_finnish(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    go(
        intake,
        run,
        ctx,
        FINNISH_BODY,
        intent="order_status",
        language="fi",
        translated="Where is our order SO-2026-01842? I need to know about the delivery.",
        script=[call("get_order", ref=PO), call("get_shipment_tracking", so_no=SO), FINISH],
        answers=[status_answer],
    )


@then("it offers to continue in English")
def _offers_english(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    assert run.context.language == "en"
    assert "English" in draft_of(run)["body_text"]
    # the offer is written by code, not by the model: the model's own paragraphs do not hold it
    assert all("English" not in p["text"] for p in _paragraphs(draft_of(run)))


@given(parsers.parse('the ticket has subtasks "{first}" and "{second}"'))
def _has_subtasks(ctx: dict[str, Any], first: str, second: str) -> None:
    arrange(ctx).update(
        intent=first,
        secondary=((second, 0.8),),
        script=[
            call("get_order", ref=PO),
            call("get_shipment_tracking", so_no=SO),
            FINISH,
            call("get_order", ref=PO),
            call("list_documents", so_no=SO),
            FINISH,
        ],
        facts={"document_type": "BL_COPY"},
    )
    ctx["subtasks"] = (first, second)


@when("the reply is drafted")
def _reply_drafted(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    go(intake, run, ctx, "Hello,\n\nWhere is PO NH-4471, and please send the B/L copy.\n")


@then("the reply addresses both subtasks")
def _addresses_both(ctx: dict[str, Any]) -> None:
    run: Drafted = ctx["result"]
    assert run.context.subtasks == ctx["subtasks"]
    assert {p["subtask"] for p in _paragraphs(draft_of(run))} == set(ctx["subtasks"])


@then("the coverage check passes")
def _coverage(ctx: dict[str, Any]) -> None:
    checks = importlib.import_module("agent.drafting.checks")
    models = importlib.import_module("agent.drafting.models")
    run: Drafted = ctx["result"]
    stored = draft_of(run)
    output = models.DraftOutput(
        language=stored["language"],
        paragraphs=[models.Paragraph(**{"decline": None, **p}) for p in _paragraphs(stored)],
        commitments=[],
        handoff=None,
    )
    assert checks.uncovered_subtasks(output, list(ctx["subtasks"])) == []
