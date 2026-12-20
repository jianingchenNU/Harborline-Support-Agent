"""Helpers of the M5.5 (escalation) tests: mail onto the real webhook, the worker job with fake
models, and reads of the rows escalation writes (case files, watchers, notifications).

Everything runs on `IntakeEnv` (rolled-back dev Postgres, FakeContactLookup, a recording
commerce-mcp that REFUSES write tools, a recording outbound port, fake models): no network, no
real model. Rows are read as the schema owner; tables are those of migration 0006.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from fakes.classify_env import classification_response
from fakes.contacts import ANNA
from fakes.eml import DEFAULT_AUTH_RESULTS, FAILING_AUTH_RESULTS
from fakes.intake_env import IntakeEnv
from fakes.m51c_env import deliver

BANK_TEXT = "Our bank changed, please update our refund account to IBAN DE89 3704 0044 0532 0130 00"
LEGAL_TEXTS = (
    "Our lawyers will contact you regarding breach of contract",
    "We have filed a dispute with our bank for this payment",
)
SANCTIONS_TEXT = "Please change the port of discharge to a port in Restrictedland"
# a message from nobody we know: the contact lookup finds nothing, authentication fails
STRANGER = "mallory@evil.example"
EVIL_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=evil.example; dkim=pass header.d=evil.example",
)
OURS = DEFAULT_AUTH_RESULTS[0]
INTENT_FOR_TEXT: tuple[tuple[str, str], ...] = (
    ("IBAN", "payment_details_change"),
    ("lawyers", "legal_or_chargeback"),
    ("dispute with our bank", "legal_or_chargeback"),
    ("port of discharge", "order_modification"),
)


def intent_for(body: str) -> str:
    """The recorded classifier answer a scenario text stands for (a fixture, not a model)."""
    for needle, intent in INTENT_FOR_TEXT:
        if needle in body:
            return intent
    return "order_status"


async def send(
    env: IntakeEnv,
    mid: str,
    body: str,
    *,
    intent: str | None = None,
    sender: str = ANNA,
    auth: tuple[str, ...] | None = None,
    ticket: Any = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[dict[str, Any], Any]:
    """Deliver one mail and run the worker job over it with a classifier that answers `intent`
    (default: the one `INTENT_FOR_TEXT` names). Returns the webhook ids and the run result."""
    ids = await deliver(
        env,
        mid,
        ticket=ticket,
        sender=sender,
        auth_results=auth,
        body=body,
        extra_headers=extra_headers,
    )
    result = await env.process(
        ids["message_id"],
        classify=[classification_response(intent or intent_for(body), 0.93)],
    )
    return ids, result


async def rows(env: IntakeEnv, sql: str, **params: Any) -> list[dict[str, Any]]:
    async with env.factory() as s:
        result = await s.execute(text(sql), params)
        return [dict(r._mapping) for r in result]


async def case_files(env: IntakeEnv, ticket_id: Any) -> list[dict[str, Any]]:
    return await rows(
        env, "SELECT * FROM app.case_files WHERE ticket_id = :t ORDER BY created_at", t=ticket_id
    )


async def watchers(env: IntakeEnv, ticket_id: Any) -> list[dict[str, Any]]:
    return await rows(
        env, "SELECT * FROM app.ticket_watchers WHERE ticket_id = :t ORDER BY watcher", t=ticket_id
    )


async def notifications(env: IntakeEnv, ticket_id: Any) -> list[dict[str, Any]]:
    return await rows(
        env,
        "SELECT * FROM app.notifications WHERE ticket_id = :t ORDER BY recipient, kind",
        t=ticket_id,
    )


async def effects(env: IntakeEnv, message_id: Any) -> list[tuple[str, int]]:
    got = await rows(
        env,
        "SELECT node, seq FROM app.graph_node_effects WHERE message_id = :m ORDER BY node, seq",
        m=message_id,
    )
    return [(r["node"], r["seq"]) for r in got]


async def effect_update(env: IntakeEnv, message_id: Any, node: str, seq: int = 0) -> Any:
    got = await rows(
        env,
        'SELECT "update" FROM app.graph_node_effects WHERE message_id = :m AND node = :n'
        " AND seq = :s",
        m=message_id,
        n=node,
        s=seq,
    )
    assert len(got) == 1, f"{len(got)} recorded effects for {node}/{seq}"
    return got[0]["update"]


async def set_ticket(env: IntakeEnv, ticket_id: Any, **columns: Any) -> None:
    """Arrange columns the intake fixture cannot (flags, escalated_to, status_reason)."""
    sets = ", ".join(
        f"{k} = CAST(:{k} AS jsonb)" if k == "flags" else f"{k} = :{k}" for k in columns
    )
    values = {k: (json.dumps(v) if k == "flags" else v) for k, v in columns.items()}
    sql = f"UPDATE app.tickets SET {sets} WHERE id = :t"  # noqa: S608
    async with env.factory() as s:
        await s.execute(text(sql), {"t": ticket_id, **values})
        await s.commit()


def sent(env: IntakeEnv) -> list[Any]:
    assert env.outbound is not None  # set by `IntakeEnv.process`
    return env.outbound.sent


def fast_calls(env: IntakeEnv) -> list[Any]:
    assert env.fast_model is not None  # set by `IntakeEnv.process`
    return list(env.fast_model.calls)


def assert_silent(env: IntakeEnv) -> None:
    """07: no outbound email, and no tool other than read tools (the recording MCP refuses a
    write tool by raising, so a write would also have failed the job)."""
    assert sent(env) == []
    assert env.mcp.write_calls == []


__all__ = [
    "BANK_TEXT",
    "EVIL_AUTH",
    "FAILING_AUTH_RESULTS",
    "LEGAL_TEXTS",
    "OURS",
    "SANCTIONS_TEXT",
    "STRANGER",
    "assert_silent",
    "case_files",
    "effect_update",
    "effects",
    "fast_calls",
    "intent_for",
    "notifications",
    "rows",
    "send",
    "sent",
    "set_ticket",
    "watchers",
]
