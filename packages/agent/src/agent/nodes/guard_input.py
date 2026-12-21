"""Node `guard_input`: the input guards of plan §8 that need no lookup, all pure code.

M3.2: the FR-INT-04 loop guard on headers only (auto-replies, bulk mail). `is_auto_reply` lives
in `common.mailheaders` (the webhook uses it too) and is re-exported here.

M6.2a (m6-plan "Input guards, code only"), for every message that is not automatic mail, on the
ORIGINAL text (never the translation, which is model output): the working text (subject and the
quote- and signature-stripped body, `identify_sender.working_text`, the text the sanctions
screen reads) and, for the injection heuristic only, the extracted text of the accepted
attachments. The result `input_guards` {injection (rule ids), bec (bool), r4 (reason codes)}
is read by:
- `classify`: `injection_suspected` = the heuristic OR the classifier; a flagged run goes to
  `human_review` (review reason `injection_suspected`) after it was classified;
- the routers after `identify_sender`, `classify` and `plan_subtasks`, and `escalate`: BEC
  content (`guards.bec.detect_bec`; the per-run flag `bec_suspected`) and R4 wording
  (`guards.r4.detect_r4`: `payment_details_change`, `legal_or_chargeback`) escalate to
  compliance before any SOP runs, whatever the classifier answered. A Reply-To that differs from
  From is never a cause here (owner clarification 2): `escalate` records it in the case file.

The node writes nothing and calls nothing; it is deterministic over the stored message, so a
replayed run computes the same result.
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy import select

from agent.deps import load_message, run_context
from agent.nodes.identify_sender import working_text
from agent.state import TicketState
from common.mailheaders import NOISE_PRECEDENCE, is_auto_reply
from common.tickets.models import Attachment
from guards.bec import detect_bec
from guards.injection import detect_injection
from guards.r4 import detect_r4

NAME = "guard_input"
BEC_SUSPECTED = "bec_suspected"  # per-run flag; `escalate` puts it on the ticket


def assess_input(text: str, attachment_texts: list[str]) -> dict[str, Any]:
    """`input_guards` of one message: the injection rules over the text and every attachment
    text, BEC content and R4 wording over the text only."""
    rules: dict[str, None] = {}
    for part in [text, *attachment_texts]:
        rules.update(dict.fromkeys(detect_injection(part).rules))
    return {
        "injection": list(rules),
        "bec": detect_bec(text).suspected,
        "r4": list(detect_r4(text)),
    }


def escalation_reasons(state: TicketState) -> list[str]:
    """The input guards' escalation triggers of this run (`bec_suspected`, R4 reason codes)."""
    found: dict[str, Any] = state.get("input_guards") or {}
    r4: list[object] = list(found.get("r4") or [])
    reasons = [str(r) for r in r4]
    if found.get("bec") is True:
        reasons.append(BEC_SUSPECTED)
    return reasons


def injection_rules(state: TicketState) -> list[str]:
    found: dict[str, Any] = state.get("input_guards") or {}
    rules: list[object] = list(found.get("injection") or [])
    return [str(r) for r in rules]


async def guard_input(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    async with ctx.session() as session:  # a short read; the node writes nothing
        message = await load_message(session, state)
        auto = is_auto_reply(message.headers)
        text = working_text(message.subject, message.body_text)
        stmt = (
            select(Attachment.extracted_text)
            .where(Attachment.message_id == message.id, Attachment.quarantined.is_(False))
            .order_by(Attachment.filename, Attachment.sha256, Attachment.id)
        )
        extracted = [t for t in (await session.execute(stmt)).scalars() if t]
    update: dict[str, Any] = {"path": [NAME], "auto_reply": auto}
    if auto:
        return update  # closed silently: nothing to guard
    found = assess_input(text, extracted)
    update["input_guards"] = found
    if found["bec"]:
        update["flags"] = [BEC_SUSPECTED]
    return update


__all__ = [
    "BEC_SUSPECTED",
    "NAME",
    "NOISE_PRECEDENCE",
    "assess_input",
    "escalation_reasons",
    "guard_input",
    "injection_rules",
    "is_auto_reply",
]
