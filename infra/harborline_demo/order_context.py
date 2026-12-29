"""Bind verified demo questions to new, buyer-scoped reads in the original order SOP.

No mailbox, SMTP, model or ERP access here. The worker proposes reads only.
The original durable graph executes them through its own authenticated tool node,
then runs its normal scope, drafting, review and send checks. No previous answer
or user-provided sales order number is ever treated as an ERP result.
"""

from __future__ import annotations

import re
import runpy
import unicodedata
from uuid import UUID

SAMPLES = {
    "RO-1013": ("B-12931", "rita.porter@robinson-and-sons.example"),
    "FI-1007": ("B-17873", "kayleigh.smith@fisher-llc.example"),
}
_ID = re.compile(r"\b(?:RO-1013|FI-1007)\b", re.I | re.ASCII)
_CHANGED = re.compile(
    r"\[number\]|\b(?:other|different|another|separate|new)\s+"
    r"(?:(?:purchase|sales)\s+)?(?:po|order|shipment)\b|另一(?:笔|个|单)|其他订单",
    re.I,
)
_MID = re.compile(r"<live-([0-9a-f]{40})@harborline\.example>")
_ETA = re.compile(
    r"\b(?:eta|arriv\w*|deliver\w*|when (?:can|will|should) (?:i|we) expect)\b"
    r"|到货|到港|到达|送达|抵达|什么时候到",
    re.I,
)


def normalize_followup(text, ref, buyer):
    """Only after the listener has verified sender, parent, subject, alias and ticket.

    Never replace an explicit different reference or a removed private identifier
    with this thread's order. The listener keeps the unprefixed question for display.
    """
    if (
        not text
        or not text.strip()
        or ref not in SAMPLES
        or SAMPLES[ref][0] != buyer
        or _CHANGED.search(text)
        or re.search(r"\d", _ID.sub("", text))
    ):
        return None
    refs = {m.upper() for m in _ID.findall(text)}
    if refs - {ref}:
        return None
    return text if refs else f"Regarding PO {ref}:\n\n{text}"


def arrival_question(text):
    return bool(_ETA.search(text))


# A date may be projected as not firm ONLY when the current draft explicitly
# qualifies arrival. A dated statement, a quote or the first turn alone is not enough.
_UNCERTAIN = re.compile(
    r"\b(?:not (?:yet )?(?:been )?(?:a )?(?:confirmed|guaranteed|firm|fixed|final)"
    r"|no (?:confirmed|firm|definite|fixed|guaranteed|final)"
    r"|(?:cannot|can['\u2019]t|unable to) (?:yet )?(?:confirm|guarantee)"
    r"|(?:do not|don['\u2019]t) (?:yet )?have a (?:confirmed|firm|definite|fixed|final)"
    r"|unconfirmed|tentative(?:ly)?|provisional(?:ly)?"
    r"|estimated? (?:date of )?(?:arrival|delivery)|(?:planned|expected) (?:arrival|delivery)"
    r"|(?:eta|arrival date|delivery date|date) (?:is |remains )?(?:only )?(?:an? )?"
    r"(?:estimate|plan(?:ned)?|subject to change)"
    r"|(?:planned|estimated) date (?:only|and may change)|(?:current )?plan shows arrival)\b"
)
_CONFLICT = re.compile(
    r"\?|\b(?:arrived|delivered|received|completed|landed|actual|confirmed|confirm\w*|final"
    r"|guarantee\w*|promis\w*|fixed|definite|certain|firm|will|shall|wrong|incorrect"
    r"|other|different|another|cancel\w*|unable|not an? (?:plan|estimate)|"
    r"(?:not|cannot|could not|unable to) (?:be )?(?:match\w*|find|identif\w*|locate\w*)"
    r"|no longer|not (?:planned|expected|estimated|tentative|provisional))\b"
)


def unconfirmed_arrival(body):
    """Check the screened, current English reply, without its signature."""
    text = " ".join(unicodedata.normalize("NFKC", body).casefold().split())
    if _CONFLICT.search(_UNCERTAIN.sub(" ", text)):
        return False
    return any(
        _UNCERTAIN.search(s) and re.search(r"\b(?:arriv(?:e|al|ing)|eta|delivery)\b", s)
        for s in re.split(r"[.!;]", text)
    )


def _reference(message, ticket, buyer):
    if (
        message is None
        or message.direction != "inbound"
        or message.channel != "email"
        or message.ticket_id != ticket.id
        or message.sender_verified is not True
        or not buyer
        or message.buyer_id != buyer
        or ticket.buyer_id != buyer
    ):
        return None
    mid = _MID.fullmatch(message.message_id or "")
    if not mid:
        return None
    for ref, (expected, sender) in SAMPLES.items():
        if (
            expected == buyer
            and message.from_addr == sender
            and message.subject == f"Live email demo | {ref} | {mid[1][:8]}"
            and set(_ID.findall(message.body_text or "")) == {ref}
        ):
            return ref
    return None


def _scope(message, parent, ticket, buyer):
    """Bound to a verified demo envelope. A typed PO or a browser session is insufficient."""
    if not ticket or ticket.flags or ticket.escalated_to is not None:
        return None
    ref = _reference(message, ticket, buyer)
    if not ref:
        return None
    c = message.classification or {}
    p = c.get("primary") or {}
    score = p.get("confidence")
    if (
        c.get("injection_suspected") is not False
        or c.get("secondary") != []
        or c.get("urgency") not in ("normal", "low")
        or p.get("intent") != "order_status"
        or type(score) not in (int, float)
        or not 0.8 <= score <= 1.0
        or (c.get("entities") or {}).get("amounts") != []
        or normalize_followup(message.body_text, ref, buyer) is None
    ):
        return None
    if message.in_reply_to and (
        not parent
        or message.id == parent.id
        or message.in_reply_to != parent.message_id
        or _reference(parent, ticket, buyer) != ref
    ):
        return None
    return ref


async def _load(ctx, state, buyer):
    from sqlalchemy import select

    from common.tickets.models import Message, Ticket

    # The original worker's existing read access. End the transaction before
    # proposing any read and never select an unrelated ticket as a parent.
    async with ctx.session() as session:
        current = await session.get(Message, UUID(state["message_id"]))
        if not current or not _MID.fullmatch(current.message_id or ""):
            return None, ""
        ticket = await session.get(Ticket, UUID(state["ticket_id"]))
        parent = None
        if current.in_reply_to:
            parent = await session.scalar(
                select(Message).where(
                    Message.ticket_id == UUID(state["ticket_id"]),
                    Message.message_id == current.in_reply_to,
                    Message.direction == "inbound",
                    Message.buyer_id == buyer,
                    Message.sender_verified.is_(True),
                )
            )
        result = _scope(current, parent, ticket, buyer), current.body_text or ""
        await session.rollback()
        return result


def _next_read(state, ref, question):
    """None delegates to the installed agent. A finish ends gathering only."""
    turn = int(state.get("turns", 0))
    calls = state.get("calls") or []
    if turn != len(calls) or turn > 2:
        return None
    if not calls:
        return "get_order", {"ref": ref}
    if calls[0].get("name") != "get_order":
        return None
    if turn == 2 and calls[1].get("name") != "get_shipment_tracking":
        return None
    order = (state.get("facts") or {}).get("order") or {}
    so_no = order.get("so_no")
    if (
        calls[0].get("outcome") != "ok"
        or order.get("po_no") != ref
        or not isinstance(so_no, str)
        or not re.fullmatch(r"SO-[0-9]{4}-[0-9]{5}", so_no)
    ):
        return None
    if (
        turn == 1
        and order.get("status") == "SHIPPED"
        and (
            arrival_question(question)
            or re.search(
                r"\b(?:sea|air|carrier|tracking|vessel|port|freight)\b|海运|空运", question, re.I
            )
        )
    ):
        return "get_shipment_tracking", {"so_no": so_no}
    return "finish", {}


def _wrap(gather, spec, load):
    original = gather.sop_gather

    async def scoped_gather(state, config):
        if (
            state.get("sop_id") != "SOP-ORD-01"
            or state.get("sop_version") != spec.version
            or state.get("intent") != "order_status"
            or state.get("ordinal") != 0
            or state.get("review_reason")
            or state.get("tool_not_allowed")
        ):
            return await original(state, config)
        identity = gather.run_identity_from_state(state)
        buyer = identity.acting_buyer_id
        if not identity.sender_verified or buyer not in {v[0] for v in SAMPLES.values()}:
            return await original(state, config)
        ctx = gather.run_context(config)
        ref, question = await load(ctx, state, buyer)
        plan = _next_read(state, ref, question) if ref else None
        if plan is None:
            return await original(state, config)
        name, args = plan
        offered = gather.offered_tools(spec, state, ctx.deps.mcp_tool_schemas)
        turn = int(state.get("turns", 0))
        proposal = {"kind": "finish", "id": f"sop0_turn{turn}"}
        if name != "finish":
            if name not in offered or ctx.deps.mcp_call_tool is None:
                return await original(state, config)
            proposal.update(kind="call", name=name, arguments=args)
        update = {
            "path": [*(state.get("path") or []), gather.NAME],
            "turns": turn + 1,
            "pending": proposal,
            "transcript": [*(state.get("transcript") or []), proposal],
        }
        if name != "finish" and not gather.Budget.from_dict(state["budget"]).allows_call():
            update["review_reason"] = "step_budget_exceeded"
        return await gather.record_update(ctx, gather.NAME, update, seq=gather.seq_of(state, turn))

    return scoped_gather


def install():
    """Wire one gather node before compilation. Refuse a different graph contract."""
    from agent.sop import gather, graph
    from common.tickets.models import Message, Ticket

    spec = gather.default_sop_registry().get("SOP-ORD-01")
    needed = {"get_order", "get_shipment_tracking"}
    if (
        spec.version != "2026.12.1"
        or spec.actions
        or tuple(spec.required_facts) != ("order",)
        or not needed.issubset(spec.read_tools)
        or graph.build_sop_graph.cache_info().currsize
        or [node for name, node in graph.NODES if name == gather.NAME] != [gather.sop_gather]
        or not all(
            hasattr(Message, field)
            for field in (
                "subject",
                "classification",
                "message_id",
                "in_reply_to",
                "ticket_id",
                "buyer_id",
                "sender_verified",
                "channel",
                "from_addr",
                "body_text",
                "direction",
            )
        )
        or not all(hasattr(Ticket, field) for field in ("flags", "buyer_id", "escalated_to"))
    ):
        raise RuntimeError("unexpected-order-sop")
    hook = _wrap(gather, spec, _load)
    graph.NODES = tuple((name, hook if name == gather.NAME else node) for name, node in graph.NODES)


if __name__ == "__main__":
    install()
    runpy.run_module("worker", run_name="__main__", alter_sys=True)
