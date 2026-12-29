# Match literal CJK punctuation and typographic apostrophes in buyer mail.
"""Bind verified demo questions to new, buyer-scoped reads in the original order SOP.

No mailbox, SMTP, model or ERP access here. The worker proposes reads only.
The original durable graph executes them through its own authenticated tool node,
then runs its normal scope, drafting, review and send checks. No previous answer
or user-provided sales order number is ever treated as an ERP result.
"""

from __future__ import annotations

import re
import runpy
from dataclasses import replace
from datetime import UTC, datetime
from datetime import date as _calendar_date
from uuid import UUID

GUIDANCE = ""
MANUAL_SOURCES = {}

SAMPLES = {
    "RO-1013": ("B-12931", "rita.porter@robinson-and-sons.example"),
    "FI-1007": ("B-17873", "kayleigh.smith@fisher-llc.example"),
}
_PUBLIC_REF = re.compile(r"(?<![\w-])(?:RO-1013|FI-1007)(?![\w-])", re.I | re.ASCII)
_ORDINARY = re.compile(
    r"(?<![\w+/-])(?:"
    r"(?P<ref>RO-1013|FI-1007)|"
    r"(?P<iso>20[0-9]{2}-[0-9]{2}-[0-9]{2})|"
    r"(?P<cn>20[0-9]{2}年[0-9]{1,2}月[0-9]{1,2}日)|"
    r"(?P<count>[1-9][0-9]{0,2}[ \t]*"
    r"(?:(?:business[ \t]+)?(?:days?|hours?|weeks?)|cartons?|box(?:es)?|pieces?|items?|units?|"
    r"packages?|pallets?|天|小时|小時|周|週|个工作日|個工作日|箱|件|包|个|個))"
    r")(?![\w+/-])",
    re.I | re.ASCII,
)
_NUMBER_LABEL = re.compile(
    r"(?:\b(?:p\.?o\.?|s\.?o\.?|order|tracking|ref(?:erence)?|account|invoice|id|number|"
    r"phone|mobile|tel|code|pin|dob|birthday)|订单|訂單|单号|單號|编号|追踪号|電話|电话|生日)"
    r"(?:[ \t]+(?:number|id|no\.?))?[ \t]*(?:[:#=-][ \t]*)?$",
    re.I | re.ASCII,
)


def _ordinary_spans(text):
    """Only public references, calendar dates and small quantities with explicit units."""
    for match in _ORDINARY.finditer(text):
        if match["ref"]:
            yield match
            continue
        prefix = text[: match.start()]
        if (
            _NUMBER_LABEL.search(prefix)
            or re.search(r"[0-9][ \t().+-]*$", _PUBLIC_REF.sub(" ", prefix))
            or re.match(r"[ \t().+-]*[0-9]", text[match.end() :])
        ):
            continue
        if match["iso"] or match["cn"]:
            try:
                _calendar_date(*map(int, re.findall(r"[0-9]+", match[0])))
            except ValueError:
                continue
        yield match


def _map_other_numbers(text, transform):
    """Work on original spans, without ever putting redacted input back into the text."""
    parts = []
    start = 0
    for match in _ordinary_spans(text):
        parts.append(transform(text[start : match.start()]))
        parts.append(match[0].upper() if match["ref"] else match[0])
        start = match.end()
    parts.append(transform(text[start:]))
    return "".join(parts)


_ID = _PUBLIC_REF
_CHANGED = re.compile(
    r"\[number\]|\b(?:other|different|another|separate|new)\s+"
    r"(?:(?:purchase|sales)\s+)?(?:po|order|shipment)\b|另一(?:笔|个|单|份|张|張|個)|"
    r"(?:(?<!更)新的?|別的|别的|不同的?|其他|换个|換個)(?:订单|訂單|单号|單號)|"
    r"(?:订单|訂單|单号|單號)(?:改成|改为|换成|換成)|换单|換單|"
    r"\b(?:switch|change)(?: to)? (?:the |a )?(?:po|order)(?: number)?\b",
    re.I,
)
_MID = re.compile(r"<live-([0-9a-f]{40})@harborline\.example>")
_ETA = re.compile(
    r"\b(?:eta|arriv\w*|deliver\w*|when (?:to|(?:can|will|should|could) (?:i|we)) expect"
    r"|when (?:can|will|should|could) (?:i|we) (?:get|receive) it|when is it due"
    r"|ankunft|ankommen|liefertermin|livraison|llegada|entrega|consegna|aankomst)\b"
    r"|到货|到貨|到港|到达|到達|送达|送達|抵达|抵達|什么时候到|什麼時候到|何时到|多久能收到",
    re.I,
)


def human_request(text):
    """Mirror agent.human_request's first non-empty line on the standalone listener."""
    line = next((line for line in text.splitlines() if line.strip()), "")
    return line.strip(" \t\r\n\f\v.!?:,;\"'*").lower() == "human"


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
        or "[number]" in _map_other_numbers(text, lambda s: re.sub(r"\d", "[number]", s))
    ):
        return None
    refs = {m.upper() for m in _ID.findall(text)}
    if refs - {ref}:
        return None
    # A context prefix would hide HUMAN from the worker's first-line latch.
    return text if refs or human_request(text) else f"Regarding PO {ref}:\n\n{text}"


def arrival_question(text):
    return bool(_ETA.search(text))


# The view checks the sales order against the buyer and public PO before projection.
_EVENT_TYPES = {"DEPA": "TRANSPORT", "ARRI": "TRANSPORT", "GTOT": "EQUIPMENT", "DISC": "EQUIPMENT"}


def _events(rows, *, tracking=False):
    """Normalize only the milestones needed for delivery, using the MCP wire keys.

    The simulator preserves plans when events actually occur. Identical
    container events are common, and are one fact for this public summary.
    """
    if not isinstance(rows, list) or not rows:
        return None
    found = set()
    for row in rows:
        if not isinstance(row, dict):
            return None
        code = row.get("eventCode" if tracking else "code")
        if not isinstance(code, str) or not code:
            return None
        if code not in _EVENT_TYPES:
            continue
        loc, kind, raw = row.get("location"), row.get("classifier"), row.get("at")
        if (
            (tracking and row.get("eventType") != _EVENT_TYPES[code])
            or not isinstance(loc, str)
            or not loc.strip()
            or kind not in ("ACT", "PLN", "EST")
            or not isinstance(raw, str)
        ):
            return None
        try:
            at = datetime.fromisoformat(raw)
            if at.tzinfo is None:
                return None
            at = at.astimezone(UTC)
        except (ValueError, OverflowError):
            return None
        found.add((code, kind, loc, at))
    return found


def _shipment_evidence(order, tracking, arrival):
    """A dispatch is an actual departure. An estimate cannot establish an arrival."""
    events = _events(order.get("milestones"))
    if not events:
        return "erp_missing"
    # These demo shipments are direct. An ambiguous route is not evidence.
    origins = {loc for code, _, loc, _ in events if code == "DEPA"}
    destinations = {loc for code, _, loc, _ in events if code == "ARRI"}
    if not origins:
        return "erp_missing"
    if len(origins) > 1 or len(destinations) > 1 or origins & destinations:
        return "erp_conflict"
    departures = {at for code, k, _, at in events if code == "DEPA" and k == "ACT"}
    if not departures:
        return "erp_missing"
    if len(departures) > 1:
        return "erp_conflict"
    depart = next(iter(departures))
    arrived = {at for c, k, _, at in events if c == "ARRI" and k == "ACT"}
    # GTOT at origin is empty equipment leaving the depot, not delivery.
    delivered = {
        at for c, k, loc, at in events if c == "GTOT" and k == "ACT" and loc not in origins
    }
    status = order["status"]
    if (
        len(arrived) > 1
        or (arrived and min(arrived) < depart)
        or any(
            c in ("DISC", "GTOT")
            and k == "ACT"
            and loc not in origins
            and (loc not in destinations or not arrived or at < min(arrived))
            for c, k, loc, at in events
        )
        or (status == "SHIPPED" and arrived)
        or (status != "DELIVERED" and delivered)
    ):
        return "erp_conflict"
    if (status != "SHIPPED" and not arrived) or (status == "DELIVERED" and not delivered):
        return "erp_missing"

    # compute_eta in erp_gateway.tracking prefers actual > estimate > plan.
    # MCP omits event creation times so validate membership, never infer which
    # estimate is newest. The email must never promise a date from this list.
    dates = set()
    for kind in ("ACT", "EST", "PLN"):
        dates = {at.date().isoformat() for c, k, _, at in events if c == "ARRI" and k == kind}
        if dates:
            break
    if arrival and not dates:
        return "erp_missing"
    if tracking is not None:
        if not isinstance(tracking, dict):
            return "erp_missing"
        pol, pod = tracking.get("pol"), tracking.get("pod")
        if not isinstance(pol, str) or not isinstance(pod, str) or not pod.strip():
            return "erp_missing"
        if pol not in origins or pol == pod or (destinations and pod not in destinations):
            return "erp_mismatch"
        if (
            tracking.get("status") != status
            or _events(tracking.get("events"), tracking=True) != events
        ):
            return "erp_conflict"
        eta = tracking.get("eta")
        if (dates and (not isinstance(eta, str) or eta not in dates)) or (
            not dates and eta is not None
        ):
            return "erp_conflict"
    return None


def choose_shipping(facts, ref, *, arrival: bool):
    """Render only a verified order fact. Drafts, prior replies and buyer claims are not inputs."""
    if not isinstance(ref, str) or ref not in SAMPLES or not isinstance(arrival, bool):
        return "", "erp_unsupported"
    order = facts.get("order") if isinstance(facts, dict) else None
    if not isinstance(order, dict) or order.get("versioned") is not True:
        return "", "erp_missing"
    if order.get("po_no") != ref or order.get("matched") is not True:
        return "", "erp_mismatch"
    status = order.get("status")
    if status not in ("SHIPPED", "ARRIVED", "DELIVERED"):
        return "", "erp_unsupported"
    reason = _shipment_evidence(order, facts.get("tracking"), arrival)
    if reason:
        return "", reason

    if status == "DELIVERED":
        body = f"Your sample order {ref} has been delivered."
    elif status == "ARRIVED":
        body = f"Your sample order {ref} has arrived at the destination port."
    else:
        body = f"Your sample order {ref} has shipped."
        if arrival:
            body += " We are still waiting for a firm arrival date."
    return body, "shipping_summary"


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


def _classification_prompt(load):
    """Add guidance in this worker process only. Keep all verdicts and guards intact."""
    header, _, guidance = GUIDANCE.partition("\n")
    version = re.fullmatch(r"<!-- version: (demo-mail-\d+) -->", header)
    if not version or not guidance.strip():
        raise RuntimeError("missing-mail-guidance")

    def guided(name):
        original = load(name)
        if name != "classify":
            return original
        return replace(
            original,
            version=f"{original.version} + {version[1]}",
            text=original.text + "\n\n" + guidance.strip(),
        )

    return guided


def _manual():
    """The listener only imports this file. Load bundled modules inside the worker only."""
    import sys
    from types import ModuleType

    names = ("manual_order", "manual_erp", "manual_check")
    if tuple(MANUAL_SOURCES) != names or any(name in sys.modules for name in names):
        raise RuntimeError("unexpected-manual-worker-modules")
    # runpy starts this file as __main__. Give the reader access to the very
    # same shipment checks used by the listener, without a sys.path dependency.
    module = ModuleType("order_context")
    module._shipment_evidence = _shipment_evidence
    if sys.modules.setdefault("order_context", module)._shipment_evidence is not _shipment_evidence:
        raise RuntimeError("unexpected-order-validator")
    for name in names:
        module = ModuleType(name)
        sys.modules[name] = module
        exec(compile(MANUAL_SOURCES[name], name + ".py", "exec"), module.__dict__)  # noqa: S102
    module.install()


def install():
    """Wire one gather node before compilation. Refuse a different graph contract."""
    from agent import classify as classifier
    from agent.nodes import classify as classify_node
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
    if (
        classifier.load_prompt is not classify_node.load_prompt
        or classifier.PROMPT_NAME != "classify"
    ):
        raise RuntimeError("unexpected-classification-contract")
    guided = _classification_prompt(classifier.load_prompt)
    guided("classify")  # Verify compatibility before polling for any mail.
    _manual()
    classifier.load_prompt = classify_node.load_prompt = guided
    graph.NODES = tuple((name, hook if name == gather.NAME else node) for name, node in graph.NODES)


if __name__ == "__main__":
    install()
    runpy.run_module("worker", run_name="__main__", alter_sys=True)
