"""What the SOP subgraph's models see (constitution IV; changelog v1.1.15 "Identity and
context").

The email: the message processed in THIS run only (subject, English working text, extracted
text of accepted attachments, image descriptions: the classifier's input, `build_input`) inside
one `<untrusted_email>` block; no header, no earlier message of the thread, so a message not
from the ticket's buyer never reaches the context of another message's run. It is read in a
short transaction that is closed before any model call.

Tool results: inside one `<untrusted_tool_result>` block each (fields such as an order
reference or a customer note can be influenced by a buyer); look-alike email blocks in them
are neutralised too.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from agent.deps import RunContext
from agent.nodes.classify import message_input
from agent.sop.state import SopState
from agent.untrusted import UNTRUSTED_EMAIL_TAG, neutralise, wrap_untrusted
from common.errors import NotFound
from common.tickets.models import Message

TOOL_RESULT_TAG = "untrusted_tool_result"


async def email_block(ctx: RunContext, state: SopState) -> str:
    async with ctx.session() as session:  # closed before the caller's model call
        message = await session.get(Message, UUID(state["message_id"]))
        if message is None:
            raise NotFound("message of the run does not exist")
        text, _ = await message_input(session, message)
        await session.rollback()
    return wrap_untrusted(text)


def tool_result_block(content: Any) -> str:
    text = json.dumps(content, sort_keys=True, ensure_ascii=False, default=str)
    return wrap_untrusted(neutralise(text, UNTRUSTED_EMAIL_TAG), TOOL_RESULT_TAG)


__all__ = ["TOOL_RESULT_TAG", "email_block", "tool_result_block"]
