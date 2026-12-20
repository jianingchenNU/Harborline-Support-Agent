"""structlog JSON logging to stdout with UTC ISO timestamps.

Secrets never reach a log line (owner ruling 5: `hlpat_` tokens "never logged"; m5b-plan §9):
`redact_secrets` replaces personal access tokens and JWT-shaped strings anywhere in an event
dict. It runs after the exception formatter (so formatted tracebacks are redacted too) and
before the renderer, for structlog events and for stdlib log records alike (the root logger
gets a handler with the same chain). Defence in depth: code never logs a token in the first
place.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog

REDACTED = "[redacted]"
# Any `hlpat_` run (also a malformed or truncated one) and the compact-JWT shape.
_SECRET = re.compile(r"hlpat_[A-Za-z0-9_-]*|eyJ[\w-]+\.[\w-]+\.[\w-]+")
_HANDLER_MARK = "_harborline_handler"
# HTTP/MCP client libraries log request lines, headers and bodies at DEBUG (a bearer token or an
# approval token among them); they stay at WARNING or above whatever LOG_LEVEL is (m5b-plan §9).
QUIET_CLIENT_LOGGERS = ("httpx", "httpx2", "httpcore", "httpcore2", "mcp")


def _redact(value: Any) -> Any:
    if isinstance(value, str):
        return _SECRET.sub(REDACTED, value)
    if isinstance(value, dict):
        return {k: _redact(v) for k, v in value.items()}  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, list):
        return [_redact(v) for v in value]  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, tuple):
        return tuple(_redact(v) for v in value)  # pyright: ignore[reportUnknownVariableType]
    return value


def redact_secrets(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """structlog processor: redact PATs and JWT shapes in every value of the event."""
    for key, value in list(event_dict.items()):
        event_dict[key] = _redact(value)
    return event_dict


def configure_logging(level: str = "INFO") -> None:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            redact_secrets,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelNamesMapping()[level.upper()]
        ),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=False,
    )
    # stdlib loggers (libraries) go through the same redaction; the root level is left as is.
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=[
                structlog.stdlib.add_logger_name,
                structlog.processors.add_log_level,
                structlog.processors.TimeStamper(fmt="iso", utc=True),
            ],
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.format_exc_info,
                redact_secrets,
                structlog.processors.JSONRenderer(),
            ],
        )
    )
    setattr(handler, _HANDLER_MARK, True)
    root = logging.getLogger()
    for old in [h for h in root.handlers if getattr(h, _HANDLER_MARK, False)]:
        root.removeHandler(old)
    root.addHandler(handler)
    for name in QUIET_CLIENT_LOGGERS:
        client = logging.getLogger(name)
        client.setLevel(max(client.level, logging.WARNING))


def get_logger(name: str) -> Any:
    """Return a bound logger tagged with `logger=name`."""
    return structlog.get_logger().bind(logger=name)


__all__ = ["QUIET_CLIENT_LOGGERS", "REDACTED", "configure_logging", "get_logger", "redact_secrets"]
