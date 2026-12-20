# ruff: noqa: PT018
"""M5.4d: log redaction order for the api, the worker and commerce-mcp, and quiet HTTP/MCP client
loggers (m5b-plan §9 "Token never in an exception, a driver message or a failure log (B4)",
§4.4 step 4, N-R2-6; T-SEC-7d).

Owner decisions binding these tests (quoted):
- ruling 5: "tokens prefixed `hlpat_`, never logged";
- mandate 2026-12-19: "no token in checkpoints or logs".

Plan text pinned: "the redaction processor runs after structlog's exception formatter
(`format_exc_info` / `dict_tracebacks`) and before the renderer, so formatted tracebacks are
redacted too; stdlib loggers go through the same chain (`ProcessorFormatter`)" and "The HTTP client
never logs request bodies or headers (static check: no httpx/httpcore logger and no `mcp` client
library logger at DEBUG in the worker logging config)".

Interface fixed here: the three processes configure logging only through
`common.logging.configure_logging(level)`; that function pins the loggers `httpx`, `httpx2`,
`httpcore`, `httpcore2` and `mcp` (the client libraries the repository installs: `agent.tools.
mcp_http` uses `httpx2` and `mcp`) to a level of WARNING or higher whatever LOG_LEVEL and the
root level are, so a request line, header or body never reaches a log record (the token is in
the body of a write call).
"""

from __future__ import annotations

import ast
import logging
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
import structlog

from common.logging import configure_logging, redact_secrets

REPO = Path(__file__).resolve().parents[3]
TOKEN = "hlpat_" + "A1b2C3d4E5" * 4 + "xyz_-"  # 6 + 40 + 5
JWT = "eyJhbGciOiJFZERTQSIsImtpZCI6ImhsLXgifQ.eyJhcHJfaWQiOiIxMjMifQ.c2lnbmF0dXJlLWJ5dGVz"
CLIENT_LOGGERS = ("httpx", "httpx2", "httpcore", "httpcore2", "mcp")
CHILDREN = (
    "httpx2",
    "httpcore2.http11",
    "httpcore2.connection",
    "httpcore.http11",
    "mcp.client.streamable_http",
    "mcp.client.session",
)


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    saved_root = (root.level, list(root.handlers))
    names = {*CLIENT_LOGGERS, *CHILDREN}
    saved = {n: logging.getLogger(n).level for n in names}
    structlog.reset_defaults()
    yield
    structlog.reset_defaults()
    root.setLevel(saved_root[0])
    root.handlers[:] = saved_root[1]
    for n, level in saved.items():
        logging.getLogger(n).setLevel(level)


def processor_names(procs: Sequence[object]) -> list[str]:
    return [getattr(p, "__name__", type(p).__name__) for p in procs]


FORMATTERS = {"format_exc_info", "ExceptionRenderer", "ExceptionDictTransformer", "dict_tracebacks"}
RENDERERS = {"JSONRenderer", "KeyValueRenderer", "ConsoleRenderer", "LogfmtRenderer"}


# --- the structlog chain and the stdlib chain share the order ------------------------------------
def test_structlog_chain_redacts_after_the_exception_formatter_and_before_the_renderer() -> None:
    configure_logging("INFO")
    procs = list(structlog.get_config()["processors"])
    names = processor_names(procs)
    at = procs.index(redact_secrets)
    assert max(i for i, n in enumerate(names) if n in FORMATTERS) < at
    assert names[at + 1 :] and names[at + 1 :][-1] in RENDERERS and len(names) - 1 == at + 1


def test_stdlib_chain_redacts_after_the_exception_formatter_and_before_the_renderer() -> None:
    configure_logging("INFO")
    handlers = [
        h
        for h in logging.getLogger().handlers
        if isinstance(h.formatter, structlog.stdlib.ProcessorFormatter)
    ]
    assert handlers, "the root logger gets a ProcessorFormatter handler"
    formatter = handlers[-1].formatter
    assert isinstance(formatter, structlog.stdlib.ProcessorFormatter)
    procs = list(formatter.processors)
    names = processor_names(procs)
    at = procs.index(redact_secrets)
    assert max(i for i, n in enumerate(names) if n in FORMATTERS) < at
    assert len(names) - 1 == at + 1 and names[-1] in RENDERERS


def test_a_stdlib_exception_traceback_is_redacted(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    log = logging.getLogger("harborline.chain")
    try:
        raise ConnectionError(f"POST failed, body approval_token={JWT} pat={TOKEN}")
    except ConnectionError:
        log.exception("write failed")
    out = capsys.readouterr()
    shown = out.out + out.err
    assert "write failed" in shown and "ConnectionError" in shown
    assert JWT not in shown and TOKEN not in shown and "hlpat_" not in shown


def test_a_structlog_exception_traceback_is_redacted(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    log = structlog.get_logger("harborline.chain")
    try:
        raise ValueError(f"driver said {JWT}")
    except ValueError:
        log.exception("failed")
    shown = capsys.readouterr().out
    assert "failed" in shown and "ValueError" in shown and JWT not in shown


# --- every process configures logging through that one function ---------------------------------
ENTRY_POINTS = (
    "apps/api/src/api/asgi.py",
    "apps/worker/src/worker/__main__.py",
    "services/commerce-mcp/src/commerce_mcp/asgi.py",
)


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_each_process_entry_point_uses_configure_logging_and_no_other_setup(entry: str) -> None:
    tree = ast.parse((REPO / entry).read_text("utf-8"))
    calls = {ast.unparse(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert "configure_logging" in calls, entry
    assert not {"logging.basicConfig", "structlog.configure", "logging.config.dictConfig"} & calls


def test_no_source_file_sets_a_client_logger_to_debug() -> None:
    offenders: list[str] = []
    for root in ("apps", "packages", "services"):
        for path in (REPO / root).rglob("*.py"):
            if "migrations" in path.parts:
                continue
            src = path.read_text("utf-8")
            for node in ast.walk(ast.parse(src)):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "setLevel"
                    and node.args
                    and "DEBUG" in ast.unparse(node.args[0]).upper()
                ):
                    offenders.append(f"{path.relative_to(REPO)}:{node.lineno}")
    assert offenders == []


# --- client loggers stay quiet (N-R2-6) -----------------------------------------------------------
@pytest.mark.parametrize("level", ["DEBUG", "INFO", "WARNING"])
def test_client_loggers_never_log_at_debug_whatever_the_configured_level(level: str) -> None:
    logging.getLogger().setLevel(logging.DEBUG)  # what a verbose deployment (or a library) does
    configure_logging(level)
    for name in (*CLIENT_LOGGERS, *CHILDREN):
        logger = logging.getLogger(name)
        assert logger.getEffectiveLevel() >= logging.INFO, name
        assert not logger.isEnabledFor(logging.DEBUG), name


def test_a_debug_record_with_a_request_body_reaches_no_output(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    logging.getLogger().setLevel(logging.DEBUG)
    configure_logging("DEBUG")
    caplog.set_level(logging.DEBUG)
    body = f'{{"arguments": {{"approval_token": "{JWT}"}}}}'
    for name in CHILDREN:
        logging.getLogger(name).debug("send_request_body body=%s", body)
        logging.getLogger(name).debug("request headers authorization=Bearer %s", TOKEN)
    out = capsys.readouterr()
    assert (out.out + out.err).strip() == ""
    assert [r for r in caplog.records if r.name.split(".")[0] in {*CLIENT_LOGGERS}] == []


def test_warnings_of_the_client_loggers_still_get_through_redacted(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO")
    logging.getLogger("httpx2").warning("retrying request Bearer %s", TOKEN)
    shown = capsys.readouterr()
    assert "retrying request" in shown.out + shown.err
    assert TOKEN not in shown.out + shown.err
