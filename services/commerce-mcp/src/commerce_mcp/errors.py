"""Typed tool-error envelope (contracts/mcp-tools.md "Common error shape").

Every failed tool call returns `CallToolResult(is_error=True)` whose structured content is
`{"error": {type, message, retryable, details}}`. Known errors (`common.errors`) keep their
type/message/details; argument-schema failures become `ValidationError` naming only the
offending fields (never the rejected values); anything else is an internal failure with a
generic message: the exception text and traceback stay in the server log.
"""

from __future__ import annotations

import json

from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import CallToolResult, TextContent
from pydantic import ValidationError as PydanticValidationError

from common.errors import HarborlineError, Unavailable, ValidationError

INTERNAL_ERROR_MESSAGE = "internal error in commerce-mcp"


def internal_error() -> HarborlineError:
    """The error a caller sees for a crash: no exception text, not retryable."""
    return Unavailable(INTERNAL_ERROR_MESSAGE, retryable=False)


def invalid_arguments(exc: PydanticValidationError) -> ValidationError:
    fields = sorted(
        {".".join(str(part) for part in err["loc"]) or "<root>" for err in exc.errors()}
    )
    return ValidationError("invalid tool arguments", details={"fields": fields})


def classify(exc: ToolError) -> tuple[HarborlineError, bool]:
    """Map an SDK `ToolError` to (typed error, is_unexpected).

    The SDK raises `ToolError` (cause: pydantic `ValidationError`) when the arguments fail the
    input schema, and `UnexpectedToolError` (cause: whatever the tool raised) otherwise.
    """
    cause = exc.__cause__
    if isinstance(cause, HarborlineError):
        return cause, False
    if not isinstance(exc, UnexpectedToolError):
        if isinstance(cause, PydanticValidationError):
            return invalid_arguments(cause), False
        if cause is None:  # e.g. unknown tool name
            return ValidationError("unknown tool or invalid call"), False
    return internal_error(), True


def error_result(error: HarborlineError) -> CallToolResult:
    envelope = error.to_dict()
    return CallToolResult(
        is_error=True,
        content=[TextContent(type="text", text=json.dumps(envelope))],
        structured_content=envelope,
    )


__all__ = ["INTERNAL_ERROR_MESSAGE", "classify", "error_result", "internal_error"]
