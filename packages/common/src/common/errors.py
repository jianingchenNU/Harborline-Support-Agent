"""Typed errors shared by tools, gateways and the graph (contracts/mcp-tools.md error shape)."""

from __future__ import annotations

from typing import Any, ClassVar


class HarborlineError(Exception):
    """Base error. `to_dict()` renders the MCP tool error shape."""

    type: ClassVar[str] = "HarborlineError"
    default_retryable: ClassVar[bool] = False

    def __init__(
        self,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = dict(details) if details else {}
        self.retryable = self.default_retryable if retryable is None else retryable

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls.type = cls.__name__

    def to_dict(self) -> dict[str, dict[str, Any]]:
        return {
            "error": {
                "type": self.type,
                "message": self.message,
                "retryable": self.retryable,
                "details": dict(self.details),
            }
        }


class NotFound(HarborlineError):
    """Entity missing or not owned by the acting buyer (no existence leak)."""


class Conflict(HarborlineError):
    """Version mismatch or concurrent write; details carry the current version."""


class PolicyRejected(HarborlineError):
    """The policy engine refused the action."""


class Unauthorized(HarborlineError):
    """Missing/invalid credentials or approval token."""


class Unavailable(HarborlineError):
    """Dependency down or timed out."""

    default_retryable: ClassVar[bool] = True


class ValidationError(HarborlineError):
    """Input failed schema or business validation."""


__all__ = [
    "Conflict",
    "HarborlineError",
    "NotFound",
    "PolicyRejected",
    "Unauthorized",
    "Unavailable",
    "ValidationError",
]
