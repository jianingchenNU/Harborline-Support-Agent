"""Node `sop_gather`: one model turn of the SOP's bounded gather loop (plan §4.3; M5.2).

Owner carry-over (changelog v1.1.15): "tool _meta only from agent/tools/mcp_caller.py and the
message being processed; the model proposes tool name + arguments only, against the SOP
allowlist and a step budget; tool results/retrieved text wrapped as untrusted". This node only
asks the model for its next proposal; it sends nothing (`sop_call_tool` does, through
`McpToolCaller`). The model is offered the run's allowlist (`agent.sop.allowlist`, tools with a
known input schema) and the pseudo-tool `FINISH_TOOL`; never an action (write tool).

Tool choice and thinking (SOP dev tuning 2, researcher 2026-12-20): the tool choice is forced
("any") only on a model that accepts it, else "auto" (`agent.llm.capabilities.
gather_tool_choice` of the router's model id for the role: "claude-sonnet-5-5 rejects
tool_choice {"type":"any"} and {"type":"tool",...} regardless of thinking"). The model is asked
for with `thinking_off=True`: its client sends the model's thinking-off form ("disabled" on
claude-haiku-5-5, "between_tools" on claude-sonnet-5-5); the role's other uses keep their
thinking. "In M5a only read tools are called; no write tool is ever called."

One turn per superstep, recorded once (M5.1b: `node_effect`, seq = subtask ordinal * 1000 +
turn): a turn replayed after a crash returns the recorded proposal and asks the model nothing.
No transaction is open while the model is called. The model role is the SOP's `gather_model`
(owner ruling 3: a registry setting).

Outcomes: a proposal (the first tool call of the answer; an answer without a tool call, possible
under "auto", ends gathering like `FINISH_TOOL`: it counts as a turn, its text is never a fact
and never a tool call); a proposed call when the budget allows no more calls → reason
`step_budget_exceeded`; the model fails or none is bound → `model_unavailable`, no retry.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig

from agent.conversation import NO_CONVERSATION, Conversation, with_addendum, with_conversation
from agent.deps import record_update, run_context
from agent.llm.capabilities import gather_tool_choice
from agent.llm.failures import MODEL_UNAVAILABLE, failure_reason
from agent.prompt_files import load_prompt
from agent.sop.allowlist import allowed_tools
from agent.sop.budget import Budget
from agent.sop.context import conversation_of, email_block
from agent.sop.facts import missing_policy_facts
from agent.sop.state import SopState, seq_of
from agent.tools.mcp_caller import run_identity_from_state
from common.logging import get_logger
from policy.sops.registry import BUYER_FACTS, TOOL_FACTS, SopSpec, default_sop_registry

NAME = "sop_gather"
PROMPT_NAME = "sop_gather"
# The pseudo-tool a turn calls to stop gathering (never a server tool: the registry's tool
# lists do not hold it, a test checks).
FINISH_TOOL = "finish_gathering"
STEP_BUDGET_EXCEEDED = "step_budget_exceeded"
CALL, FINISH, RESULT = "call", "finish", "result"

_log = get_logger(__name__)

FX_TOOL = "get_fx_rate"
# fact -> the read tool that returns it (the inverse of `TOOL_FACTS`; SOP dev tuning 1: the
# model is told which tool looks up each fact)
FACT_TOOL: dict[str, str] = {fact: tool for tool, fact in TOOL_FACTS.items()}
_FX_LINE = (
    f"call {FX_TOOL} from the order's currency (as get_order gives it) to USD, today's rate: "
    "pass no date"
)

_FINISH_DEFINITION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": FINISH_TOOL,
        "description": "Stop gathering: the facts are found, or no tool can find them.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
}


def offered_tools(
    spec: SopSpec, state: SopState, schemas: Mapping[str, Mapping[str, Any]] | None
) -> list[str]:
    """The run's allowlist, limited to the tools whose input schema is known (sorted)."""
    identity = run_identity_from_state(state)
    allowed = allowed_tools(spec, sender_verified=identity.sender_verified)
    return sorted(name for name in allowed if schemas is not None and name in schemas)


def tool_definitions(
    names: Sequence[str], schemas: Mapping[str, Mapping[str, Any]] | None
) -> list[dict[str, Any]]:
    definitions: list[dict[str, Any]] = []
    for name in names:
        schema = dict(schemas[name]) if schemas is not None else {}
        described: object = schema.pop("description", None)
        description = (
            described.strip() if isinstance(described, str) and described.strip() else None
        )
        definitions.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description or f"Read tool {name}.",
                    "parameters": schema or {"type": "object", "properties": {}},
                },
            }
        )
    return [*definitions, _FINISH_DEFINITION]


def facts_to_look_up(spec: SopSpec) -> list[str]:
    """The ERP facts a run of the SOP looks up: its required tool facts, then those its policy
    derives from (`missing_policy_facts` with nothing known yet, e.g. `fx_rate`)."""
    derived = missing_policy_facts(spec.sop_id, {}, {})
    return [f for f in dict.fromkeys([*spec.required_facts, *derived]) if f in FACT_TOOL]


def fact_lines(spec: SopSpec, offered: Sequence[str]) -> list[str]:
    """One line per fact: the tool that looks it up, or that the customer states it."""
    lines: list[str] = []
    for fact in facts_to_look_up(spec):
        tool = FACT_TOOL[fact]
        if tool not in offered:
            lines.append(f"- {fact}: none of your tools looks it up")
        elif tool == FX_TOOL:
            lines.append(f"- {fact}: {_FX_LINE}")
        else:
            lines.append(f"- {fact}: call {tool}")
    lines.extend(
        f"- {fact}: stated by the customer, not looked up"
        for fact in spec.required_facts
        if fact in BUYER_FACTS
    )
    return lines


def build_messages(
    spec: SopSpec,
    offered: Sequence[str],
    email: str,
    transcript: Sequence[Mapping[str, Any]],
    conversation: Conversation = NO_CONVERSATION,
) -> list[BaseMessage]:
    prompt = load_prompt(PROMPT_NAME)
    facts = "\n".join(fact_lines(spec, offered)) or "- none: nothing to look up"
    tools = ", ".join(offered) or "none"
    system = (
        f"{with_addendum(prompt.text, conversation)}\n\n"
        f"SOP: {spec.sop_id} (version {spec.version})\n"
        f"Facts and the tool that looks each up:\n{facts}\n"
        f"Tools you may use: {tools}, {FINISH_TOOL}"
    )
    human = with_conversation(email, conversation)
    messages: list[BaseMessage] = [SystemMessage(content=system), HumanMessage(content=human)]
    for step in transcript:
        if step["kind"] == CALL:
            messages.append(
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": step["name"],
                            "args": dict(step["arguments"]),
                            "id": step["id"],
                            "type": "tool_call",
                        }
                    ],
                )
            )
        elif step["kind"] == RESULT:
            messages.append(ToolMessage(content=step["content"], tool_call_id=step["id"]))
    return messages


def proposal_of(reply: BaseMessage, call_id: str) -> dict[str, Any]:
    """The first tool call of the answer as a proposal; `finish` for the finish tool or none
    (a text-only answer: its text is dropped, never a fact or a call)."""
    calls = reply.tool_calls if isinstance(reply, AIMessage) else []
    if not calls or calls[0]["name"] == FINISH_TOOL:
        return {"kind": FINISH, "id": call_id}
    first = calls[0]
    arguments: object = cast(object, first.get("args"))
    args = dict(cast(Mapping[str, Any], arguments)) if isinstance(arguments, Mapping) else {}
    return {"kind": CALL, "id": call_id, "name": str(first["name"])[:128], "arguments": args}


async def sop_gather(state: SopState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    spec = default_sop_registry().get(state["sop_id"])
    turn = int(state.get("turns", 0))
    seq = seq_of(state, turn)
    schemas = ctx.deps.mcp_tool_schemas
    offered = offered_tools(spec, state, schemas)
    email = await email_block(ctx, state)  # short read, closed before the model call
    earlier = await conversation_of(ctx, state)
    messages = build_messages(spec, offered, email, state.get("transcript") or [], earlier)
    base: dict[str, Any] = {"path": [*(state.get("path") or []), NAME], "turns": turn + 1}
    try:
        model = ctx.deps.models.get(spec.gather_model, thinking_off=True)
        choice = gather_tool_choice(ctx.deps.models.model_id(spec.gather_model))
        bound = model.bind_tools(tool_definitions(offered, schemas), tool_choice=choice)
        reply = await bound.ainvoke(messages)
    except Exception as err:
        reason = failure_reason(err)
        _log.warning(
            "sop_gather_failed",
            ticket_id=state["ticket_id"],
            sop_id=spec.sop_id,
            reason=reason,
            error=type(err).__name__,
        )
        return await record_update(
            ctx, NAME, {**base, "pending": None, "review_reason": reason}, seq=seq
        )

    proposal = proposal_of(reply, f"sop{int(state.get('ordinal', 0))}_turn{turn}")
    update: dict[str, Any] = {
        **base,
        "pending": proposal,
        "transcript": [*(state.get("transcript") or []), proposal],
    }
    budget = Budget.from_dict(state["budget"])
    if proposal["kind"] == CALL and not budget.allows_call():
        update["review_reason"] = STEP_BUDGET_EXCEEDED
    _log.info(
        "sop_gather_turn",
        ticket_id=state["ticket_id"],
        sop_id=spec.sop_id,
        turn=turn,
        finished=proposal["kind"] == FINISH,
        over_budget="review_reason" in update,
    )
    return await record_update(ctx, NAME, update, seq=seq)


__all__ = [
    "CALL",
    "FINISH",
    "FINISH_TOOL",
    "MODEL_UNAVAILABLE",
    "NAME",
    "RESULT",
    "STEP_BUDGET_EXCEEDED",
    "build_messages",
    "fact_lines",
    "facts_to_look_up",
    "offered_tools",
    "proposal_of",
    "sop_gather",
    "tool_definitions",
]
