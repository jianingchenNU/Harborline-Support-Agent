"""The one place where a commerce-mcp call gets its `_meta` (M3.6, owner items A and G).

`_meta` (ticket, sender_verified, acting buyer) is built by deterministic code from the identity
of the message processed in THIS run: `run_identity_from_state` reads the ticket id, the message
id and the `sender` written by `identify_sender`, and nothing else. A model-proposed call
(`ProposedToolCall`) is a name and arguments; it has no field for identity, and an argument key
that looks like one is refused at any depth before anything else is checked.

Check order of `McpToolCaller.call`: reserved key → unknown tool → not allowed → arguments
against the tool's input schema (unknown properties refused even when the schema is open).
Only then is the tool called, with `meta=self.meta()`. The server stays the enforcement point
(contracts/mcp-tools.md); this module only makes sure it is told the truth.

The SOP subgraph (M5.2, `agent.sop.call_tool`) builds one `McpToolCaller` per call from
`run_identity_from_state` and the SOP run's allowlist; `caller_for_run` stays the default for a
run without an SOP allowlist.
Logs carry the tool name, the ticket id and the outcome; never arguments or results.
"""

from __future__ import annotations

from collections.abc import Awaitable, Iterable, Mapping
from typing import Any, Protocol, Self, cast

from jsonschema import Draft202012Validator  # pyright: ignore[reportMissingTypeStubs]
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr, model_validator

from common.logging import get_logger

REFUSED_RESERVED_KEY = "reserved_key"
REFUSED_UNKNOWN_TOOL = "unknown_tool"
REFUSED_NOT_ALLOWED = "not_allowed"
REFUSED_INVALID_ARGUMENTS = "invalid_arguments"

# Argument keys a proposed call may never carry, at any depth: identity, and what only the
# worker may fix (approval token, idempotency key).
RESERVED_KEYS: frozenset[str] = frozenset(
    {
        "_meta",
        "meta",
        "acting_buyer_id",
        "sender_verified",
        "ticket_id",
        "approval_token",
        "idempotency_key",
    }
)

# The tools a run may call without an approval: tier R0 of contracts/mcp-tools.md, table
# "Read tools (tier R0)", minus `find_contact_by_email` (the worker's own lookup in
# `agent.contacts`, sent without `_meta`; it is not offered to a model). A tool that is not in
# this list is never allowed, so a new server tool is closed until it is added here.
READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "get_buyer_profile",
        "list_orders",
        "get_order",
        "get_shipment_tracking",
        "get_invoice",
        "list_documents",
        "get_product",
        "search_products",
        "get_claims",
        "get_refund_history",
        "get_fx_rate",
        "get_auto_approved_total",
        "get_known_contact_domains",
        "get_reference_scope",
    }
)
# M6.1c (owner decision 3): read tools the worker's CODE calls and a model is never offered:
# not in the SOP registry's read vocabulary, never in a run's allowlist (`agent.sop.allowlist`).
# M6.2a: `get_known_contact_domains`, the look-alike check's known contact domains.
# M6.1: `get_reference_scope`, read after a model's `get_order` answered NotFound (the scope never
# reaches the model; `cross_account_reference` flag for another buyer's order).
CODE_ONLY_READ_TOOLS: frozenset[str] = frozenset(
    {"get_auto_approved_total", "get_known_contact_domains", "get_reference_scope"}
)

_log = get_logger(__name__)


def _normalise(key: str) -> str:
    """Lower-case letters and digits only: `" __Sender-Verified"` → `senderverified`."""
    return "".join(ch for ch in key.casefold() if ch.isalnum())


_RESERVED_NORMALISED = frozenset(_normalise(key) for key in RESERVED_KEYS)


class ToolCallRefused(Exception):
    """A proposed call that was not sent. `reason` is one of the `REFUSED_*` values."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ProposedToolCall(BaseModel):
    """What a model may propose: a tool name and its arguments. Nothing else."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: StrictStr
    arguments: dict[str, Any]


class RunIdentity(BaseModel):
    """Who the run acts for: the sender of the message being processed, never the ticket's
    buyer. There is an acting buyer exactly when the sender is verified."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: StrictStr
    message_id: StrictStr
    sender_verified: StrictBool
    acting_buyer_id: StrictStr | None = None

    @model_validator(mode="after")
    def _buyer_only_when_verified(self) -> Self:
        if self.sender_verified != bool(self.acting_buyer_id):
            raise ValueError("an acting buyer is set exactly when the sender is verified")
        return self


def _lookup(state: Mapping[str, object], key: str) -> object:
    try:
        return state[key]
    except KeyError:
        return None


def run_identity_from_state(state: Mapping[str, object]) -> RunIdentity:
    """The identity of a run from its graph state. Reads `ticket_id`, `message_id` and `sender`
    only. Verified means `sender["verified"] is True` with a buyer id; anything else is an
    unverified run without an acting buyer."""
    ticket_id, message_id = state["ticket_id"], state["message_id"]
    if not isinstance(ticket_id, str) or not isinstance(message_id, str):
        raise TypeError("the run state has no ticket id / message id")
    sender = _lookup(state, "sender")
    buyer_id: str | None = None
    if isinstance(sender, Mapping):
        fields = cast(Mapping[str, object], sender)
        buyer = fields.get("buyer_id")
        if fields.get("verified") is True and isinstance(buyer, str) and buyer:
            buyer_id = buyer
    return RunIdentity(
        ticket_id=ticket_id,
        message_id=message_id,
        sender_verified=buyer_id is not None,
        acting_buyer_id=buyer_id,
    )


class CallTool(Protocol):
    """`call_tool(name, arguments, *, meta)` → the MCP SDK's `CallToolResult`."""

    def __call__(self, name: str, arguments: dict[str, Any], *, meta: Any) -> Awaitable[Any]: ...


def _has_reserved_key(value: object) -> bool:
    if isinstance(value, Mapping):
        for key, inner in cast(Mapping[object, object], value).items():
            if isinstance(key, str) and _normalise(key) in _RESERVED_NORMALISED:
                return True
            if _has_reserved_key(inner):
                return True
    elif isinstance(value, (list, tuple)):
        return any(_has_reserved_key(inner) for inner in cast(Iterable[object], value))
    return False


_SUBSCHEMA_MAPS = ("properties", "$defs", "definitions", "patternProperties")
_SUBSCHEMA_LISTS = ("anyOf", "oneOf", "allOf", "prefixItems")
_SUBSCHEMAS = ("items", "additionalProperties", "not", "if", "then", "else")


def _closed(schema: object) -> object:
    """A copy of a JSON schema in which every object schema that declares `properties` and says
    nothing about others refuses them."""
    if not isinstance(schema, Mapping):
        return schema
    out: dict[str, object] = dict(cast(Mapping[str, object], schema))
    for word in _SUBSCHEMA_MAPS:
        inner = out.get(word)
        if isinstance(inner, Mapping):
            out[word] = {k: _closed(v) for k, v in cast(Mapping[str, object], inner).items()}
    for word in _SUBSCHEMA_LISTS:
        inner = out.get(word)
        if isinstance(inner, list):
            out[word] = [_closed(v) for v in cast(list[object], inner)]
    for word in _SUBSCHEMAS:
        if word in out:
            out[word] = _closed(out[word])
    if "properties" in out and "additionalProperties" not in out:
        out["additionalProperties"] = False
    return out


def fits_schema(arguments: dict[str, Any], schema: Mapping[str, Any]) -> bool:
    """Whether the arguments fit the tool's input schema. Top-level names the schema does not
    declare never fit. A schema that cannot be used fits nothing."""
    properties: object = schema.get("properties")
    declared = (
        set(cast(Mapping[str, object], properties))
        if isinstance(properties, Mapping)
        else set[str]()
    )
    if not set(arguments) <= declared:
        return False
    try:
        closed = cast(dict[str, Any], _closed(schema))
        Draft202012Validator.check_schema(closed)
        validator: Any = Draft202012Validator(closed)  # the package ships no type information
        return validator.is_valid(arguments) is True
    except Exception:  # schema or reference errors of the validator: refuse
        return False


class McpToolCaller:
    """Sends model-proposed calls for ONE run. The identity, the tool schemas and the allowlist
    are fixed at construction; there is no way to change them afterwards."""

    def __init__(
        self,
        call_tool: CallTool,
        *,
        identity: RunIdentity,
        tool_schemas: Mapping[str, Mapping[str, Any]],
        allowed: Iterable[str],
    ) -> None:
        self._call_tool = call_tool
        self._identity = identity
        self._schemas = dict(tool_schemas)
        self._allowed = frozenset(allowed)

    def meta(self) -> dict[str, Any]:
        """The `_meta` of every call of this run (a fresh dict). `acting_buyer_id` is present
        only for a verified sender: omitted otherwise, not null."""
        meta: dict[str, Any] = {
            "ticket_id": self._identity.ticket_id,
            "sender_verified": self._identity.sender_verified,
        }
        if self._identity.sender_verified and self._identity.acting_buyer_id:
            meta["acting_buyer_id"] = self._identity.acting_buyer_id
        return meta

    def _refuse(self, reason: str, tool: str | None) -> ToolCallRefused:
        # `tool` is None for a name the server does not know: model text is not logged.
        _log.warning(
            "tool_call_refused", tool=tool, ticket_id=self._identity.ticket_id, outcome=reason
        )
        return ToolCallRefused(reason)

    async def call(self, proposed: ProposedToolCall) -> Any:
        name, arguments = proposed.name, proposed.arguments
        known = name in self._schemas
        if _has_reserved_key(arguments):
            raise self._refuse(REFUSED_RESERVED_KEY, name if known else None)
        if not known:
            raise self._refuse(REFUSED_UNKNOWN_TOOL, None)
        if name not in self._allowed:
            raise self._refuse(REFUSED_NOT_ALLOWED, name)
        if not fits_schema(arguments, self._schemas[name]):
            raise self._refuse(REFUSED_INVALID_ARGUMENTS, name)
        result = await self._call_tool(name, arguments, meta=self.meta())
        _log.info(
            "tool_call",
            tool=name,
            ticket_id=self._identity.ticket_id,
            outcome="error" if getattr(result, "is_error", False) is True else "ok",
        )
        return result

    async def write(self, name: str, arguments: dict[str, Any]) -> Any:
        """Send one APPROVED write (m5b-plan §4.4 step 4; M5.4c): only `execute_actions` calls
        this, with arguments built by code from the approved action (payload, `expected_version`,
        `idempotency_key` and, for R2/R3, `approval_token`). The reserved keys are what the worker
        itself adds here, so they are not refused; the tool must be allowed for this caller and
        known to commerce-mcp. Nothing of the arguments is logged (the token is in them)."""
        if name not in self._schemas:
            raise self._refuse(REFUSED_UNKNOWN_TOOL, None)
        if name not in self._allowed:
            raise self._refuse(REFUSED_NOT_ALLOWED, name)
        result = await self._call_tool(name, arguments, meta=self.meta())
        _log.info(
            "tool_write",
            tool=name,
            ticket_id=self._identity.ticket_id,
            outcome="error" if getattr(result, "is_error", False) is True else "ok",
        )
        return result


def caller_for_run(
    state: Mapping[str, object],
    *,
    call_tool: CallTool,
    tool_schemas: Mapping[str, Mapping[str, Any]],
) -> McpToolCaller:
    """The caller of one run. A run that goes to a human (`review_reason`, e.g. a cross-buyer
    sender) may call no tool; any other run may call the read-only tools."""
    allowed = frozenset[str]() if _lookup(state, "review_reason") else READ_ONLY_TOOLS
    return McpToolCaller(
        call_tool,
        identity=run_identity_from_state(state),
        tool_schemas=tool_schemas,
        allowed=allowed,
    )


__all__ = [
    "CODE_ONLY_READ_TOOLS",
    "READ_ONLY_TOOLS",
    "REFUSED_INVALID_ARGUMENTS",
    "REFUSED_NOT_ALLOWED",
    "REFUSED_RESERVED_KEY",
    "REFUSED_UNKNOWN_TOOL",
    "RESERVED_KEYS",
    "CallTool",
    "McpToolCaller",
    "ProposedToolCall",
    "RunIdentity",
    "caller_for_run",
    "fits_schema",
    "run_identity_from_state",
]
