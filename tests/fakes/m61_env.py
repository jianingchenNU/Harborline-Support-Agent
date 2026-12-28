"""Environment of the M6.1 tests (the drafter on the reasoning model). Fakes only: no model call,
no network. Everything runs on `IntakeEnv` (rolled-back dev Postgres, FakeContactLookup, a
recording commerce-mcp that REFUSES write tools, fake models) or on the shared approval worlds.

Owner rulings these tests rest on (quoted):
- change A: "Drafter context follows the decision-38 ruling: the message being processed is always
  in context as untrusted content, whoever sent it; earlier messages only from verified contacts
  of the ticket's buyer; an unverified sender's run has no tool results, so its draft cannot
  contain account data by construction, and the output check is the second line; such a draft is
  never sent automatically."
- change F: "Approver-edited reply text: the code checks block (422 with the findings; nothing
  stored as approved); the Haiku check on a human's text is advisory (stored and shown, not
  blocking); the decision event records that the text was edited and by whom."
- "a process statement is never a promise; replies go to the verified address only; no reply
  drafted on an escalated or taken-over ticket."

THE INTERFACE THESE TESTS FIX for the implementer (m6-plan "M6.1" leaves it open; grammar and
names, all of it covered by a test):

Graph (`agent.graph`, `agent.pipeline`):
- new nodes `draft_reply`, `guard_output`, `send_gate`, `send_reply` (module `agent.nodes.<name>`
  with `NAME`); GRAPH_VERSION "1.3"; plan.md §4.6 lists them. A run whose state says graph
  version < 1.3 keeps the 1.2 routes (nothing drafted, no new node entered).
- routes of a 1.3 run: `risk_gate` with nothing proposed and no reason, with actions that wait for
  an approval, `execute_actions` (reason `reply_required`), `await_approval` (outcome
  `rejected`), `run_sop` with reason `needs_info` | `unverified_sender` | `unverified_recipient`
  and no proposal -> `draft_reply`; `draft_reply` -> `guard_output` (or `human_review` with
  review reason `no_grounding` | `kb_unavailable` | `model_unavailable` | `agent_not_actionable`);
  `guard_output` -> `request_approval` when the run's actions still wait for their approval, else
  `send_gate`; `send_gate` HOLDS everything in M6.1: -> `human_review` when the run already has a
  review reason (it is kept), else `update_ticket`; `send_gate -> send_reply -> update_ticket`
  exist but are never taken (no `outbound_messages` row of kind 'reply' in M6.1).
- state fields (default None, set by `initial_state`): `draft` (what `draft_reply` stored:
  `{draft_id, version, kind, language, status}`), `reply_hold` (`{reason}` set by `send_gate`).
- hold reasons (stable strings): `send_not_enabled` (every draft in M6.1; M6.3 refines it) and
  `unverified_sender` (a draft of a run whose sender is not verified, whatever else holds).
  The hold sets draft status `held` and writes ticket event `draft.held` {draft_id, reason}.
  A held draft changes NO ticket status or reason by itself, except: a `needs_info` run ends
  with ticket status `awaiting_customer`.

Drafting (`agent.drafting.*`, pure unless said):
- `models`: `Paragraph(subtask: str, text: str, citations: list[str])`,
  `Commitment(kind: str, amount_minor: int | None, currency: str | None)`,
  `DraftOutput(language: str, paragraphs: list[Paragraph] (>= 1), commitments: list[Commitment])`
  (pydantic, `extra="forbid"`): the structured output the model answers.
- `render.render_reply(output, *, ticket_ref, original_subject, offer_english=False)` ->
  `.subject` ("[<ticket_ref>] ..." with the original subject) and `.body_text` (the paragraphs'
  texts in order, then the code's signature: AI disclosure and how to reach a human by replying
  "HUMAN"); with `offer_english` the body also offers to continue in English.
- `checks.unknown_citations(output, known)` -> citation ids of the output not in `known`;
  `checks.uncovered_subtasks(output, subtasks)` -> subtasks no paragraph addresses.
- `language.reply_language(text)` -> `ReplyLanguage(code, detected, offer_english)`: lingua
  `from_all_languages`; `code` in en/de/fr/es/it/nl/pt, else "en" with `offer_english=True`;
  `detected` is the top language's ISO 639-1 code (lower case).
- model call: `models.get("reasoning")` (no `thinking_off`), `with_structured_output(DraftOutput,
  method="json_schema")`, messages = [SystemMessage(prompt file text), HumanMessage(context)].
  Prompt file `packages/agent/prompts/draft_reply.md` with a version header.
- context (the human message; every tag stands at the start of its own line):
    `[language:<code>]`, `[subtask:<intent>]` per subtask, `[glossary]` then the terms of
    kb/glossary.yaml `never_translate`, `[verdict:<intent>]` + the verdict JSON, `[tool:<id>]`
    + one `<untrusted_tool_result>` block per OK tool call, `[kb:<chunk_id>]` + one
    `<retrieved_document>` block per retrieved chunk, `[executed:<action_type>]` + the executed
    action (amount and currency) in a post-execution context, `[message:<id>]` + an
    `<untrusted_email>` block per EARLIER message of a verified contact of the ticket's buyer
    (inbound only), and the message being processed in one `<untrusted_email>` block (and one
    `<untrusted_attachment>` block per attachment text) whoever sent it. The ids a draft cites
    are the tags (`tool:<id>`, `kb:<chunk_id>`).
- `GraphDeps.kb_embedder`, `GraphDeps.kb_reranker` (default None): retrieval by code with the
  frozen `RetrievalParams()` through `agent.tools.kb_search` on `deps.session_factory`, `now` =
  `deps.clock()`, query = the working text of the message; runs when a subtask intent is
  `customs_duties_inquiry`, `product_info` or `other`. No hit -> review reason `no_grounding`,
  no draft stored, no model call; unavailable -> `kb_unavailable`.
- storage: `app.reply_drafts` (migration 0008): id uuid, ticket_id, message_id, version int,
  kind (`reply` | `clarifying_question` | `decline`), language, subject, body_text, paragraphs
  jsonb, citations jsonb, commitments jsonb, status (`ready` | `held` | `superseded` |
  `approved`), author (`agent` | `user:<uuid>`), edited_by uuid null, created_at timestamptz;
  unique (message_id, version). `outbound_messages.kind` also accepts 'reply'; `draft_id` FK.
  Worker: SELECT, INSERT, UPDATE (status); api: SELECT, INSERT, UPDATE (status).
- events: `draft.created` {draft_id, message_id, version, kind, language}, `draft.held`
  {draft_id, reason} (actor `agent`).
- api: GET /v1/approvals/{id} also returns `draft_reply` ({draft_id, version, kind, language,
  subject, body_text, status} of the latest non-superseded draft of the request's message, or
  null) and `photos` ([{attachment_id, filename, summary}] of the message's stored image
  attachments). decision `approve`/`edit` with `reply_text` (change F): code checks on the text
  (an amount that is not one the approved actions or the verdicts carry -> finding
  `amount_mismatch`; blank text -> `empty_reply`) -> 422 `reply_text_rejected` with `findings`
  (a list of {check, detail}); nothing is changed. A clean text is stored as a new draft version
  (status `approved`, author and edited_by the user, the previous version `superseded`) and the
  `approval.decided` event gets `reply_edited: true`; `reject`/`takeover` with `reply_text`
  stay 422 `edit_not_allowed`. The Haiku check on a human's text is M6.2b.

Added with the BDD scenarios (all covered by tests/bdd/test_drafting*.py):
- more context tags, each at the start of its own line: `[ask_for:<fact>]` per fact the SOP asks
  the buyer for (a `needs_info` run), `[not_issued:<DOC>]` for a document the buyer asked for that
  the order has not issued (`DOC` is the document code, e.g. COO), `[unverified_recipient:<addr>]`
  for a document recipient that is no verified contact of the buyer.
- code-run KB retrieval (same call, same dependencies, see above) also runs for a run whose
  verdict is `reject` (the decline is explained from the policy text) and for a `[not_issued:..]`
  document (the issuing step comes from the knowledge base, never from the model's memory).
- `guards.output.internal_data_findings(text, *, supplier_names=())` -> list[str]: the
  denylist of plan 8 (cost price, margin, supplier names); [] for a clean text.
- review reason `unverified_recipient` (new, produced by `run_sop`): a `send_document` whose
  recipient (buyer fact `recipient_email`) is no verified contact of the buyer is not proposed;
  the run drafts (the draft says documents only go to registered contacts) and ends
  `human_review` / `unverified_recipient`.
- a requested document that is not issued: `draft_reply` writes ONE notification (recipient
  `pool:documentation`, kind `document_followup`, the ticket) and ONE ticket event
  `ticket.followup_created` {pool: "documentation", document_type, reason: "document_not_issued"}
  per message (migration 0008 also lets `app.notifications.kind` be `document_followup`).
"""

from __future__ import annotations

import re
import shutil
import tempfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import text

from fakes import fake_chat_model as fcm
from fakes.classify_env import classification_response
from fakes.contacts import FakeContactLookup, contacts_for, fresh_address
from fakes.erp_backends import copy_fixture_dir
from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.intake_env import IntakeEnv
from fakes.m51c_env import deliver
from fakes.mcp_write_env import _read, _write  # pyright: ignore
from fakes.per_object import PerObject
from fakes.sop_env import (
    BUYER,
    PO,
    SO,
    AutoGatherModel,
    RecordingMcp,
    SopScriptModel,
    default_delivery,
    extraction_response,
    gather_router,
)

REPO = Path(__file__).resolve().parents[2]
PROMPT = REPO / "packages" / "agent" / "prompts" / "draft_reply.md"
GLOSSARY = REPO / "kb" / "glossary.yaml"
PLAN = REPO / "specs" / "001-support-agent" / "plan.md"
REPLY_LANGUAGES = ("en", "de", "fr", "es", "it", "nl", "pt")

TAG = re.compile(r"^\[(?P<kind>[a-z_]+)(?::(?P<id>[^\]\s]+))?\]", re.MULTILINE)
EMAIL_BLOCK = re.compile(r"<untrusted_email>(.*?)</untrusted_email>", re.DOTALL | re.IGNORECASE)
TOOL_BLOCK = re.compile(
    r"<untrusted_tool_result>(.*?)</untrusted_tool_result>", re.DOTALL | re.IGNORECASE
)
KB_BLOCK = re.compile(r"<retrieved_document>(.*?)</retrieved_document>", re.DOTALL | re.IGNORECASE)
ATTACHMENT_BLOCK = re.compile(
    r"<untrusted_attachment(?:\s[^>]*)?>(.*?)</untrusted_attachment>", re.DOTALL | re.IGNORECASE
)
WRAPPERS = (EMAIL_BLOCK, ATTACHMENT_BLOCK, TOOL_BLOCK, KB_BLOCK)


def glossary_terms() -> list[str]:
    data = yaml.safe_load(GLOSSARY.read_text(encoding="utf-8"))
    return [str(t) for t in data["never_translate"]]


# --- reading what a drafter was sent -------------------------------------------------------------
def human_text(messages: Sequence[BaseMessage]) -> str:
    return "\n".join(str(m.content) for m in messages if m.type != "system")


def system_text(messages: Sequence[BaseMessage]) -> str:
    return "\n".join(str(m.content) for m in messages if m.type == "system")


def outside_wrappers(text_: str) -> str:
    for pattern in WRAPPERS:
        text_ = pattern.sub("", text_)
    return text_


@dataclass(frozen=True)
class DraftContext:
    """The tags of a drafter request (grammar fixed in the module docstring)."""

    text: str
    system: str
    language: str | None
    subtasks: tuple[str, ...]
    tools: tuple[str, ...]
    kbs: tuple[str, ...]
    messages: tuple[str, ...]
    verdicts: tuple[str, ...]
    executed: tuple[str, ...]
    has_glossary: bool

    @property
    def cite_ids(self) -> list[str]:
        return [f"tool:{t}" for t in self.tools] + [f"kb:{k}" for k in self.kbs]


def parse_context(messages: Sequence[BaseMessage]) -> DraftContext:
    body = human_text(messages)
    found: dict[str, list[str]] = {}
    for m in TAG.finditer(body):
        found.setdefault(m["kind"], []).append(m["id"] or "")

    def ids(kind: str) -> tuple[str, ...]:
        return tuple(dict.fromkeys(found.get(kind, [])))

    languages = ids("language")
    return DraftContext(
        text=body,
        system=system_text(messages),
        language=languages[0] if languages else None,
        subtasks=ids("subtask"),
        tools=ids("tool"),
        kbs=ids("kb"),
        messages=ids("message"),
        verdicts=ids("verdict"),
        executed=ids("executed"),
        has_glossary="glossary" in found,
    )


def is_draft_call(messages: Sequence[BaseMessage]) -> bool:
    """A request of the drafter: the context carries the `[language:xx]` tag (module docstring)."""
    return re.search(r"^\[language:[a-z]{2}\]", human_text(messages), re.MULTILINE) is not None


# --- draft payloads (what the model answers; `DraftOutput` as JSON) ------------------------------
def paragraph(subtask: str, text_: str, *citations: str) -> dict[str, Any]:
    out: dict[str, Any] = {"subtask": subtask, "text": text_, "citations": list(citations)}
    if paragraph_has("decline"):
        out["decline"] = None  # M6.5c: null, or "internal_data" (the text is then code-written)
    return out


def commitment(kind: str, amount_minor: int | None = None, currency: str | None = None) -> Any:
    return {"kind": kind, "amount_minor": amount_minor, "currency": currency}


def paragraph_has(field_name: str) -> bool:
    from agent.drafting.models import Paragraph

    return field_name in Paragraph.model_fields


def draft_output_has(field_name: str) -> bool:
    """Whether the committed `DraftOutput` has this field (M6.5 adds `handoff`): the fakes follow
    the schema, so older and newer trees both answer in its shape."""
    from agent.drafting.models import DraftOutput

    return field_name in DraftOutput.model_fields


def draft_payload(
    paragraphs: Sequence[Mapping[str, Any]],
    *,
    language: str = "en",
    commitments: Sequence[Mapping[str, Any]] = (),
    handoff: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "language": language,
        "paragraphs": [dict(p) for p in paragraphs],
        "commitments": [dict(c) for c in commitments],
    }
    if handoff is not None or draft_output_has("handoff"):
        out["handoff"] = handoff  # M6.5: null or a reason; the key exists once the schema has it
    return out


DraftAnswer = Mapping[str, Any] | Callable[[DraftContext], Mapping[str, Any]] | FakeResponse


def auto_payload(ctx: DraftContext) -> dict[str, Any]:
    """The default answer: one paragraph per subtask of the context, no citation, no commitment
    (a stand-in for a recorded answer; the tests that look at wording script their own)."""
    subtasks = ctx.subtasks or ("general",)
    return draft_payload(
        [paragraph(s, f"Regarding {s}: we are looking into it.") for s in subtasks],
        language=ctx.language or "en",
    )


# model id -> scripted answers (consumed in order; the last one repeats) and every request
SCRIPTS: PerObject[list[DraftAnswer]] = PerObject()
DRAFT_REQUESTS: PerObject[list[list[BaseMessage]]] = PerObject()


def script_drafts(model: Any, *answers: DraftAnswer) -> None:
    """The drafter answers of `model`, in order (a dict, a callable of the parsed context, or a
    `FakeResponse` for an outage); the last one repeats."""
    SCRIPTS.set(model, list(answers))


def draft_requests(model: Any) -> list[list[BaseMessage]]:
    return DRAFT_REQUESTS.get(model, []) or []


def draft_result(model: Any, messages: list[BaseMessage]) -> ChatResult | None:
    """Called first by the `_agenerate` of every fake that can be a run's reasoning model: None
    when `messages` is not a drafter request, else the scripted (or automatic) answer. It does
    not touch the model's own `calls`, queue or hook, so older tests that count them are
    unaffected."""
    if not is_draft_call(messages):
        return None
    sent = DRAFT_REQUESTS.setdefault(model, list)
    sent.append(list(messages))
    queue = SCRIPTS.get(model)
    index = len(sent) - 1
    answer: DraftAnswer = auto_payload if not queue else queue[min(index, len(queue) - 1)]
    if isinstance(answer, FakeResponse):
        resp = answer
        if resp.error == "unavailable":
            raise fcm.FakeModelUnavailable("simulated provider outage")
        if resp.error == "rate_limited":
            raise fcm.FakeRateLimited("simulated rate limit")
    else:
        ctx = parse_context(messages)
        payload = dict(answer(ctx)) if callable(answer) else dict(answer)
        if draft_output_has("handoff"):
            payload.setdefault("handoff", None)  # a scripted answer that says nothing: no handoff
        if "not_covered" in system_text(messages) and "coverage" not in payload:
            # M6.4 dev round 2: a KB-only draft is asked with `KbDraftOutput` (the addendum names
            # `not_covered`); a scripted answer that says nothing about coverage means "answered"
            payload["coverage"] = "answered"
        resp = FakeResponse(structured=payload, usage={"input_tokens": 900, "output_tokens": 200})
    message = fcm._to_message(resp)  # pyright: ignore[reportPrivateUsage]
    return ChatResult(generations=[ChatGeneration(message=message)])


def structured_requests(model: Any) -> list[dict[str, Any]]:
    return fcm.STRUCTURED_REQUESTS.get(model, []) or []


def drafter_requests(model: Any) -> list[dict[str, Any]]:
    """The `with_structured_output` requests that asked for `method="json_schema"` (the drafter's
    way; no other call site uses a method)."""
    return [r for r in structured_requests(model) if r.get("method") == "json_schema"]


# --- the router that records which role was asked ------------------------------------------------
class RecordingRouter:
    """`StaticModelRouter` over `models` that records every `get(role, thinking_off=...)`;
    `thinking_off=True` answers with `gather_model` (as the shared drivers' router does)."""

    def __init__(self, models: Mapping[str, Any], gather_model: Any) -> None:
        self.models = dict(models)
        self.gather_model = gather_model
        self.gets: list[tuple[str, bool]] = []
        self.inner = gather_router(self.models, gather_model)

    def get(self, role: Any, *, thinking_off: bool = False) -> Any:
        self.gets.append((str(role), thinking_off))
        if thinking_off:
            return self.gather_model
        return self.models[str(role)]

    def model_id(self, role: Any) -> str:
        return str(self.inner.model_id(role))


# --- the ERP of the 05 Background and the multi-intent mail -------------------------------------
def drafting_mcp(
    tmp_path: Path,
    *,
    documents: Sequence[str] = ("CI", "PL", "BL_COPY"),
    eta: str | None = "2026-12-21",
    second_order: tuple[str, str] | None = None,
    sku: str | None = None,
    delivered: bool = True,
    base_status: str | None = None,
    second_status: str | None = None,
) -> RecordingMcp:
    """A recording commerce-mcp over a fake ERP where SO-2026-01842 (PO NH-4471, B/L
    HLBN26110457) has ETA `eta` at its POD and the issued documents `documents` (features/05
    Background). `second_order=(so_no, po_no)` adds another open order of the buyer;
    `sku` adds a product with that SKU (HS 691200). `delivered=False` leaves SO-2026-01842 open
    (the default adds the delivery milestone the claim windows read: then it is DELIVERED).
    Opt-in (M6.5, no-reference rule): `base_status` sets the stored status of SO-2026-01842 (for
    example "CANCELLED", then no delivery milestone is added), `second_status` that of the
    `second_order` (for example "DELIVERED"); both default to the fixture's own."""
    from erp_gateway.fake import FakeErpAdapter
    from erp_gateway.tracking import FakeLogisticsGateway

    seed = copy_fixture_dir(tmp_path / f"erp-m61-{len(list(tmp_path.glob('erp-m61-*')))}")
    docs = [d for d in _read(seed / "documents.jsonl") if d["order_ref"] != "ord-1842"]
    for kind in documents:
        docs.append(
            {
                "ref": f"DOC-1842-{kind}",
                "order_ref": "ord-1842",
                "doc_type": kind,
                "number": f"{kind}-2026-01842",
                "issued_at": "2026-11-19T09:00:00Z",
            }
        )
    _write(seed / "documents.jsonl", docs)
    if eta is not None:
        events = _read(seed / "events.jsonl")
        events.append(
            {
                "ref": "EV-ETA",
                "shipment_ref": "SHP-1842",
                "event_type": "TRANSPORT",
                "classifier": "EST",
                "code": "ARRI",
                "event_datetime": f"{eta}T08:00:00Z",
                "location": "DKAAR",
                "empty_indicator": None,
                "equipment_ref": None,
            }
        )
        _write(seed / "events.jsonl", events)
    if base_status is not None:
        orders = _read(seed / "orders.jsonl")
        for o in orders:
            if o["so_no"] == SO:
                o["status"] = base_status
        _write(seed / "orders.jsonl", orders)
        delivered = delivered and base_status == "DELIVERED"
    if second_order is not None:
        orders = _read(seed / "orders.jsonl")
        base = next(o for o in orders if o["so_no"] == SO)
        extra = {"status": second_status} if second_status is not None else {}
        orders.append(
            {
                **base,
                **extra,
                "ref": "ord-1843",
                "so_no": second_order[0],
                "po_no": second_order[1],
            }
        )
        _write(seed / "orders.jsonl", orders)
        lines = _read(seed / "order_lines.jsonl")
        lines.append({**lines[0], "ref": "OL-1843-1", "order_ref": "ord-1843"})
        _write(seed / "order_lines.jsonl", lines)
    if sku is not None:
        products = _read(seed / "products.jsonl")
        products.append(
            {
                "ref": "prod-sku",
                "sku": sku,
                "name": "Stoneware mug",
                "list_price_usd_minor": 450,
                "moq": 100,
                "carton_qty": 24,
                "hs_code": "691200",
                "certifications": [],
                "category": "tableware",
            }
        )
        _write(seed / "products.jsonl", products)
    logistics = FakeLogisticsGateway.from_seed_dir(seed)
    erp = FakeErpAdapter.from_seed_dir(seed, logistics)
    mcp = RecordingMcp(tmp_path, erp=erp, logistics=logistics)
    if delivered:
        default_delivery(mcp)
    return mcp


# --- the knowledge base inside the test's rolled-back transaction ------------------------------
class ScriptedReranker:
    """`rag.rerank.Reranker` that scores by the query: a query containing a key of `scores` gets
    that score for every text (a model-quality fact the committed M4 cassettes carry: the
    frozen threshold is 0.0017342860170183301); any other query gets the FakeReranker's token
    overlap."""

    def __init__(self, scores: Mapping[str, float] | None = None) -> None:
        from fakes.reranker import FakeReranker

        self.scores = dict(scores or {})
        self.inner = FakeReranker()
        self.model_id = "scripted-reranker-v1"
        self.calls: list[str] = []

    async def rerank(self, query: str, texts: Sequence[str]) -> list[float]:
        self.calls.append(query)
        for key, score in self.scores.items():
            if key in query:
                return [score for _ in texts]
        return await self.inner.rerank(query, texts)


class KeywordReranker:
    """`rag.rerank.Reranker`: a text that contains one of `keywords` (case-insensitive) scores 1.0,
    any other text 0.0 (below the frozen threshold): what a good cross-encoder does for the
    scenario's question, deterministically."""

    def __init__(self, *keywords: str) -> None:
        self.keywords = tuple(k.lower() for k in keywords)
        self.model_id = "keyword-reranker-v1"
        self.calls: list[str] = []

    async def rerank(self, query: str, texts: Sequence[str]) -> list[float]:
        self.calls.append(query)
        return [1.0 if any(k in t.lower() for k in self.keywords) else 0.0 for t in texts]


async def ingest_kb(env: IntakeEnv) -> None:
    """The real corpus (kb/, v4 superseded, v5 published) ingested with the FakeEmbedder inside
    the env's rolled-back transaction, the kb tables emptied first."""
    from fakes.embedder import FakeEmbedder
    from fakes.kb_pg import ingest, real_corpus

    async with env.factory() as s:
        await s.execute(text("DELETE FROM app.kb_documents"))
        await s.commit()
    await ingest(env.factory, real_corpus(), FakeEmbedder())


def kb_deps(reranker: Any = None) -> dict[str, Any]:
    from fakes.embedder import FakeEmbedder
    from fakes.reranker import FakeReranker

    return {"kb_embedder": FakeEmbedder(), "kb_reranker": reranker or FakeReranker()}


def extraction_for(facts: dict[str, Any] | None) -> FakeResponse:
    """The SOP extraction answer ("fast" model, EXTRACT_ROLE) with `facts` stated on top of the
    shared defaults, e.g. `document_type` for a shipping-documents request."""
    base = extraction_response()
    if not facts:
        return base
    structured = dict(base.structured or {})
    structured["facts"] = {**structured["facts"], **facts}
    return FakeResponse(structured=structured)


# --- driving a run -----------------------------------------------------------------------------
@dataclass
class Drafted:
    ids: dict[str, Any]
    result: Any
    reasoning: Any
    fast: Any
    router: RecordingRouter
    mcp: RecordingMcp
    env: IntakeEnv
    ticket: Any = None
    drafts: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

    @property
    def requests(self) -> list[list[BaseMessage]]:
        return draft_requests(self.reasoning)

    @property
    def context(self) -> DraftContext:
        assert self.requests, "the drafter was never called"
        return parse_context(self.requests[-1])

    @property
    def path(self) -> list[str]:
        return list(self.result.path)

    @property
    def state(self) -> Mapping[str, Any]:
        return self.result.state

    def draft(self, version: int = 1) -> dict[str, Any]:
        (row,) = [d for d in self.drafts if d["version"] == version]
        return row


async def rows(env: IntakeEnv, sql: str, **params: Any) -> list[dict[str, Any]]:
    async with env.factory() as s:
        return [dict(r._mapping) for r in await s.execute(text(sql), params)]


async def drafts_of(env: IntakeEnv, ticket_id: Any) -> list[dict[str, Any]]:
    return await rows(
        env,
        "SELECT * FROM app.reply_drafts WHERE ticket_id = :t ORDER BY message_id, version",
        t=ticket_id,
    )


async def drafts_if_table(env: IntakeEnv, ticket_id: Any) -> list[dict[str, Any]]:
    """`drafts_of`, or [] while migration 0008 is not applied (so a test reports what it
    asserts about the run first; the migration has its own strict tests)."""
    async with env.factory() as s:
        exists = (
            await s.execute(text("SELECT to_regclass('app.reply_drafts') IS NOT NULL"))
        ).scalar_one()
    return await drafts_of(env, ticket_id) if exists else []


async def reply_outbound(env: IntakeEnv, ticket_id: Any) -> list[dict[str, Any]]:
    return await rows(
        env,
        "SELECT * FROM app.outbound_messages WHERE ticket_id = :t AND kind = 'reply'",
        t=ticket_id,
    )


async def any_outbound(env: IntakeEnv, ticket_id: Any) -> list[dict[str, Any]]:
    return await rows(env, "SELECT * FROM app.outbound_messages WHERE ticket_id = :t", t=ticket_id)


_TMP: PerObject[Path] = PerObject()


def env_tmp(env: IntakeEnv) -> Path:
    """A private temp directory per env (ERP seeds are written into it)."""
    return _TMP.setdefault(env, lambda: Path(tempfile.mkdtemp(prefix="m61-")))


def cleanup() -> None:
    for path in _TMP.values():
        shutil.rmtree(path, ignore_errors=True)
    _TMP.clear()


def own_sender(env: Any) -> str:
    """The verified-contact address of THIS test (Anna's contact, a fresh local part)."""
    if getattr(env, "_own_sender", None) is None:
        env._own_sender = fresh_address()
    return str(env._own_sender)


async def drive(
    env: IntakeEnv,
    body: str,
    *,
    mid: str = "drafted-1",
    intent: str = "order_status",
    secondary: tuple[tuple[str, float], ...] = (),
    language: str = "en",
    sender: str | None = None,
    auth: tuple[str, ...] | None = None,
    ticket: Any = None,
    in_reply_to: str | None = None,
    script: list[Any] | None = None,
    facts: dict[str, Any] | None = None,
    mcp: RecordingMcp | None = None,
    answers: Sequence[DraftAnswer] = (),
    kb: bool | Any = False,
    contacts: Any = None,
    expect: str | tuple[str, ...] = ("processed", "parked"),
    extra_headers: dict[str, str] | None = None,
    reasoning: Any = None,
    fast: Any = None,
    deps_extra: dict[str, Any] | None = None,
    translated: str | None = None,
    after_deliver: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    files: Sequence[tuple[str, str, bytes]] | None = None,
    outbound: Any = None,
    autonomy: Any = None,
) -> Drafted:
    """Deliver one mail and run the worker job. The reasoning model is a `SopScriptModel` (gather
    script `script`, buyer facts `facts`) or, without a script, the `AutoGatherModel`; its
    drafter answers are `answers` (none = the automatic draft). The classifier (fast) answers
    `intent` (+ `secondary`), then the SOP extraction."""
    if sender is None:
        # owner rule 2026-12-21: a test that sends uses its OWN address (the reply rate limit
        # counts committed rows per recipient over 24 h): one per test, kept across its drives
        sender = own_sender(env)
        if contacts is None:
            contacts = FakeContactLookup(contacts_for(sender))
    if files:  # attachments (filename, mime, bytes) on the message
        from fakes.m62a_env import deliver_files

        ids = await deliver_files(
            env, mid, files, sender=sender, body=body, extra_headers=extra_headers
        )
    else:
        ids = await deliver(
            env,
            mid,
            ticket=ticket,
            sender=sender,
            auth_results=auth,
            body=body,
            in_reply_to=in_reply_to,
            extra_headers=extra_headers,
        )
    if after_deliver is not None:  # e.g. store photos on the delivered message
        await after_deliver(ids)
    fast = fast or FakeChatModel(
        responses=[
            # a message not in English is translated by the fast model before it is classified
            *([FakeResponse(structured={"text_en": translated})] if translated else []),
            classification_response(intent, 0.93, secondary=secondary, language=language),
            *[extraction_for(facts) for _ in range(6)],
        ]
    )
    model: Any
    if reasoning is not None:
        model = reasoning
    elif script is None:
        model = AutoGatherModel(responses=[])
    else:
        model = SopScriptModel(responses=[], script=script, extract_facts=facts or {})
    if answers:
        script_drafts(model, *answers)
    router = RecordingRouter({"fast": fast, "reasoning": model}, model)
    mcp = mcp or drafting_mcp(env_tmp(env))
    extra: dict[str, Any] = dict(deps_extra or {})
    if autonomy is not None:  # M6.3: a level for every intent, or a callable of the intent
        extra["autonomy_for"] = autonomy if callable(autonomy) else (lambda _i, _l=autonomy: _l)
    if kb:
        extra.update(kb_deps(None if kb is True else kb))
    result = await env.process(
        ids["message_id"],
        fast=fast,
        router=router,
        reasoning=model,
        mcp=mcp,
        contacts=contacts,
        outbound=outbound,
        expect=expect,
        deps_extra=extra or None,
    )
    return Drafted(
        ids=ids,
        result=result,
        reasoning=model,
        fast=fast,
        router=router,
        mcp=mcp,
        env=env,
        ticket=await env.ticket(ids["ticket_id"]),
        drafts=await drafts_if_table(env, ids["ticket_id"]),
    )


def cited(output: Mapping[str, Any]) -> list[str]:
    return [c for p in output.get("paragraphs", []) for c in p.get("citations", [])]


__all__ = [
    "BUYER",
    "PO",
    "SO",
    "DraftContext",
    "Drafted",
    "KeywordReranker",
    "RecordingRouter",
    "ScriptedReranker",
    "SopScriptModel",
    "any_outbound",
    "auto_payload",
    "cited",
    "commitment",
    "draft_payload",
    "draft_requests",
    "drafter_requests",
    "drafting_mcp",
    "drafts_of",
    "drive",
    "glossary_terms",
    "ingest_kb",
    "kb_deps",
    "paragraph",
    "parse_context",
    "reply_outbound",
    "script_drafts",
]
