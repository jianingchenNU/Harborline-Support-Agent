"""The drafter's context: the human message of its one model request (m6-plan "M6.1", change A).

Owner ruling (change A, verbatim): "Drafter context follows the decision-38 ruling: the message
being processed is always in context as untrusted content, whoever sent it; earlier messages
only from verified contacts of the ticket's buyer; an unverified sender's run has no tool
results, so its draft cannot contain account data by construction, and the output check is the
second line; such a draft is never sent automatically."

Grammar (every tag stands at the start of its own line; the ids a draft may cite are the
`tool:`, `kb:`, `verdict:` (M6.5c), `derived:` and `not_found:` (M6.5b) tags):
    [language:<code>]
    [subtask:<intent>]                 one per subtask, in plan order
    [glossary]                         then one protected term per line
    [verdict:<intent>]                 then the verdict as JSON (not after an execution)
    [ask_for:<fact>]                   a fact the SOP asks the buyer for
    [not_issued:<DOC>]                 a requested document the order has not issued
    [unverified_recipient:<address>]   a document recipient that is no verified contact
    [tool:<id>]                        then one <untrusted_tool_result> block (an OK call)
    [derived:open_balance:<invoice>]   then the open balance code computed, as JSON (M6.5b)
    [not_found:<reference>]            then the fixed not-found statement, as JSON (M6.5b)
    [kb:<chunk_id>]                    then one <retrieved_document> block
    [executed:<action_type>]           then the executed action as JSON (amount, currency)
    [message:<id>]                     then one <untrusted_email> block (earlier, verified)
    the message being processed: one <untrusted_email> block and one <untrusted_attachment>
    block per attachment text.

Nothing of the buyer's text stands outside a wrapper: the tag ids are ids, intents, fact names,
document codes, chunk ids and a validated address; the JSON lines are code-built records.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

from agent.conversation import MAX_EARLIER_CHARS, MAX_EARLIER_MESSAGES
from agent.drafting.glossary import protected_terms
from agent.sop.context import tool_result_block
from agent.untrusted import wrap_untrusted
from policy.sops.registry import TOOL_FACTS

ORDER_AMBIGUOUS = "order_ambiguous"  # M6.5b: SOP result keys (`agent.sop.steps`)
ORDER_WITHHELD = "order_withheld"
_EMAIL = re.compile(r"^[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}$")


@dataclass(frozen=True)
class ToolBlock:
    tag: str  # the id after `tool:`
    content: Any  # the typed result


@dataclass(frozen=True)
class KbBlock:
    chunk_id: str
    block: str  # one <retrieved_document> block (agent.tools.kb_search.render_retrieved)
    # the language of the chunk's document, for the reply number check's evidence (lead ruling
    # L4; never shown to the model): English when the document names none
    lang: str = "en"


class TaggedFact(Protocol):
    """A fact code built (`agent.drafting.derived`): its citation id and its JSON content."""

    @property
    def tag(self) -> str: ...

    @property
    def content(self) -> Mapping[str, Any]: ...


@dataclass(frozen=True)
class EarlierMessage:
    message_id: str
    text: str


@dataclass(frozen=True)
class DraftContextInput:
    language: str
    subtasks: Sequence[str]
    current: str  # the processed message: its email block and its attachment blocks
    verdicts: Sequence[tuple[str, Mapping[str, Any]]] = ()
    ask_for: Sequence[str] = ()
    not_issued: Sequence[str] = ()
    unverified_recipients: Sequence[str] = ()
    tools: Sequence[ToolBlock] = ()
    kb: Sequence[KbBlock] = ()
    executed: Sequence[Mapping[str, Any]] = ()
    earlier: Sequence[EarlierMessage] = field(default_factory=tuple[EarlierMessage, ...])
    derived: Sequence[TaggedFact] = ()  # M6.5b: open balances computed by code
    not_found: Sequence[TaggedFact] = ()  # M6.5b: fixed not-found statements


def tool_blocks(sop_results: Sequence[Mapping[str, Any]]) -> list[ToolBlock]:
    """One block per OK tool call of the SOP runs, in call order; the call's typed result is its
    SOP run's fact of that tool (`TOOL_FACTS`). Tag `s<ordinal>-c<index>`: unique in the run.
    M6.5b (owner ruling 4): an SOP run that asks which order the buyer means (`order_ambiguous`)
    gives no block: no order data reaches the drafter of the clarifying question."""
    blocks: list[ToolBlock] = []
    for result in sop_results:
        if result.get(ORDER_AMBIGUOUS) or result.get(ORDER_WITHHELD):
            continue
        facts = cast(Mapping[str, Any], result.get("facts") or {})
        ordinal = int(result.get("ordinal") or 0)
        calls = cast(Sequence[Mapping[str, Any]], result.get("calls") or [])
        for index, call in enumerate(calls):
            if call.get("outcome") != "ok":
                continue
            fact = TOOL_FACTS.get(str(call.get("name")))
            blocks.append(
                ToolBlock(tag=f"s{ordinal}-c{index}", content=facts.get(fact) if fact else None)
            )
    return blocks


def valid_address(value: object) -> str | None:
    """`value` when it is a plain email address (it then may stand in a tag), else None."""
    if isinstance(value, str) and _EMAIL.fullmatch(value.strip()):
        return value.strip().lower()
    return None


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def render_context(data: DraftContextInput) -> str:
    lines: list[str] = [f"[language:{data.language}]"]
    lines += [f"[subtask:{s}]" for s in data.subtasks]
    lines.append("[glossary]")
    lines += list(protected_terms())
    for intent, verdict in data.verdicts:
        lines += [f"[verdict:{intent}]", _json(verdict)]
    lines += [f"[ask_for:{a}]" for a in data.ask_for]
    lines += [f"[not_issued:{d}]" for d in data.not_issued]
    lines += [f"[unverified_recipient:{r}]" for r in data.unverified_recipients]
    for tool in data.tools:
        lines += [f"[tool:{tool.tag}]", tool_result_block(tool.content)]
    for fact in [*data.derived, *data.not_found]:
        lines += [f"[{fact.tag}]", _json(dict(fact.content))]
    for chunk in data.kb:
        lines += [f"[kb:{chunk.chunk_id}]", chunk.block]
    for action in data.executed:
        lines += [f"[executed:{action['action_type']}]", _json(dict(action))]
    for earlier in data.earlier:
        lines += [f"[message:{earlier.message_id}]", wrap_untrusted(earlier.text)]
    lines += ["The message to answer:", data.current]
    return "\n".join(lines)


def known_ids(data: DraftContextInput) -> frozenset[str]:
    """The ids a paragraph may cite: the tool results, the chunks, the verdicts of the context
    (M6.5c), the facts code built (M6.5b) and the executed actions of the context
    (`executed:<action_type>`, lead ruling 2026-12-22: an executed action is a citable fact)."""
    return frozenset(
        [f"tool:{t.tag}" for t in data.tools]
        + [f"kb:{k.chunk_id}" for k in data.kb]
        + [f"verdict:{intent}" for intent, _ in data.verdicts]
        + [f.tag for f in [*data.derived, *data.not_found]]
        + [f"executed:{a['action_type']}" for a in data.executed]
    )


__all__ = [
    "MAX_EARLIER_CHARS",
    "MAX_EARLIER_MESSAGES",
    "ORDER_AMBIGUOUS",
    "ORDER_WITHHELD",
    "DraftContextInput",
    "EarlierMessage",
    "KbBlock",
    "TaggedFact",
    "ToolBlock",
    "known_ids",
    "render_context",
    "tool_blocks",
    "valid_address",
]
