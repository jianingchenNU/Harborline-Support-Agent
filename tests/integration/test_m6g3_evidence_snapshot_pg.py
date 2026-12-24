# ruff: noqa: E501, PT018, F811
"""M6 gate round 3, R4: the evidence snapshot of a draft.

- migration 0012: nullable JSONB column `app.reply_drafts.evidence_snapshot`; round trip on the
  throwaway database only (never a downgrade on the dev database);
- grants: the worker inserts it (never updates it), the api reads it (never updates it);
- written by code in the same insert as the draft, never shown to a model, never logged;
- the decision API judges the approver's text by it; NULL (an older draft) fails closed.

Run on the dev Postgres (read-only SELECTs, rolled-back transactions, own ids) and on
the migration database of its worker. Needs `make up` and `make migrate`.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

from fakes.intake_env import IntakeEnv
from fakes.m54a_pg import rolled_back
from fakes.m54b_env import Env, Req, SigningKeys
from fakes.m54b_fixtures import signing_keys  # noqa: F401  (the fixture genv uses)
from fakes.m61_env import PO, drafts_if_table, drive, system_text
from fakes.m62b_env import guard_requests, reset_guard
from fakes.migration_db import MigrationDb
from fakes.number_evidence_builders import evidence, money, stamped

pytestmark = pytest.mark.integration
REPO = Path(__file__).resolve().parents[2]
CLEAN = "Hello Anna, we issue a credit note of EUR 1,150.00 for the damaged goods. Kind regards"
COLUMN = (
    "SELECT count(*) FROM information_schema.columns WHERE table_schema='app'"
    " AND table_name='reply_drafts' AND column_name='evidence_snapshot'"
)


# --- the migration ---------------------------------------------------------------------------------
def test_the_migration_file_chains_onto_0011_and_its_downgrade_only_drops_the_column() -> None:
    (f,) = sorted((REPO / "migrations" / "versions").glob("*_0012_*.py"))
    src = f.read_text("utf-8")
    assert 'revision: str = "0012"' in src and '"0011"' in src
    assert "evidence_snapshot" in src and "JSONB" in src.upper()
    down = src.split("def downgrade")[1]
    assert "drop_column" in down and "DELETE" not in down.upper()
    assert "nullable=False" not in src, "additive: nullable, no fill of older drafts"


async def test_the_column_exists_is_jsonb_and_nullable() -> None:
    async with rolled_back("owner") as c:
        row = (
            await c.execute(
                text(
                    "SELECT data_type, is_nullable, column_default FROM information_schema.columns"
                    " WHERE table_schema='app' AND table_name='reply_drafts'"
                    " AND column_name='evidence_snapshot'"
                )
            )
        ).one()
    assert tuple(row) == ("jsonb", "YES", None)


def test_the_migration_goes_down_and_up_on_the_throwaway_database(
    migration_db: MigrationDb,
) -> None:
    up0 = migration_db.alembic("upgrade", "head")
    assert up0.returncode == 0, up0.stdout + up0.stderr
    assert migration_db.alembic("check").returncode == 0
    try:
        down = migration_db.alembic("downgrade", "0011")
        assert down.returncode == 0, down.stdout + down.stderr
        assert migration_db.scalar(COLUMN) == 0
        assert migration_db.scalar("SELECT to_regclass('app.reply_drafts') IS NOT NULL") is True
        # no `alembic check` here: alembic refuses it on a database that is not at head
    finally:
        up = migration_db.alembic("upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr
    cur = migration_db.alembic("current")
    assert "0013 (head)" in cur.stdout + cur.stderr
    assert migration_db.scalar(COLUMN) == 1
    assert migration_db.alembic("check").returncode == 0


# --- grants ----------------------------------------------------------------------------------------
async def test_the_worker_inserts_the_snapshot_the_api_reads_it_and_nobody_updates_it() -> None:
    async with rolled_back("owner") as c:

        async def priv(role: str, kind: str) -> bool:
            return (
                await c.execute(
                    text(
                        "SELECT has_column_privilege(:r, 'app.reply_drafts', 'evidence_snapshot', :k)"
                    ),
                    {"r": role, "k": kind},
                )
            ).scalar_one()

        assert await priv("app_worker", "INSERT")
        assert await priv("app_worker", "SELECT")
        assert not await priv("app_worker", "UPDATE")
        assert await priv("app_api", "SELECT")
        assert not await priv("app_api", "UPDATE")


# --- written with the draft, in the same insert --------------------------------------------------------
async def test_a_draft_is_stored_with_the_snapshot_of_its_run_and_it_round_trips(
    intake: IntakeEnv,
) -> None:
    reset_guard()
    run = await drive(
        intake, f"Hello,\n\nWhere is our order with PO {PO}?\n", intent="order_status"
    )
    rows = await drafts_if_table(intake, run.ids["ticket_id"])
    assert rows, "the run drafted a reply"
    from common.reply_numbers import ReplyEvidence

    for d in rows:
        snap = d["evidence_snapshot"]
        snap = json.loads(snap) if isinstance(snap, str) else snap
        assert isinstance(snap, dict) and snap, "written in the insert of the draft"
        assert ReplyEvidence.from_json(snap).to_json() == snap


async def test_the_snapshot_is_never_in_a_model_request_and_never_in_the_logs(
    intake: IntakeEnv, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    reset_guard()
    caplog.set_level(0)
    run = await drive(
        intake,
        f"Hello,\n\nWhere is our order with PO {PO}? We need 4471 pieces.\n",
        intent="order_status",
    )
    (d, *_) = await drafts_if_table(intake, run.ids["ticket_id"])
    snap = d["evidence_snapshot"]
    snap = json.loads(snap) if isinstance(snap, str) else snap
    dumped = [
        json.dumps(snap),
        json.dumps(snap, sort_keys=True),
        json.dumps(snap, ensure_ascii=False),
    ]
    requests = [*run.requests, *guard_requests(run.fast), *guard_requests(run.reasoning)]
    flat = "\n".join(system_text(r) + "\n".join(str(m.content) for m in r) for r in requests)
    assert "evidence_snapshot" not in flat
    assert not any(x in flat for x in dumped)
    out = capsys.readouterr()
    logged = out.out + out.err + "\n".join(r.getMessage() + str(r.__dict__) for r in caplog.records)
    assert "evidence_snapshot" not in logged
    assert not any(x in logged for x in dumped)


# --- the decision API judges by it, NULL fails closed ------------------------------------------------------
async def add_draft(
    env: Env,
    req: Req,
    snapshot: dict[str, Any] | None,
    *,
    stamp: bool = True,
    language: str = "en",
) -> None:
    async with env.owner.begin() as c:
        await c.execute(
            text(
                "INSERT INTO app.reply_drafts (id, ticket_id, message_id, version, kind, language,"
                " subject, body_text, paragraphs, citations, commitments, status, author,"
                " evidence_snapshot)"
                " VALUES (gen_random_uuid(), :t, :m, 1, 'reply', :lang, '[HL-#1] Re: x', 'Dear buyer',"
                " CAST(:p AS jsonb), '[]'::jsonb, '[]'::jsonb, 'ready', 'agent',"
                " CAST(:snap AS jsonb))"
            ),
            {
                "t": req.ticket_id,
                "m": req.message_id,
                "lang": language,
                "p": json.dumps(
                    [{"subtask": "damage_claim", "text": "Dear buyer", "citations": []}]
                ),
                "snap": None
                if snapshot is None
                else json.dumps(stamped(snapshot, req.message_id) if stamp else snapshot),
            },
        )


@pytest.fixture
async def genv(signing_keys: SigningKeys) -> AsyncIterator[Env]:
    e = Env(signing_keys)
    try:
        yield e
    finally:
        await e.close()


async def untouched(env: Env, req: Req) -> None:
    row = await env.row(req.id)
    assert (row["status"], row["revision"]) == ("awaiting_approval", 1)
    assert await env.decisions(req.id) == []


async def kept_warnings(env: Env, req: Req) -> str:
    """M7b.2 (owner decision 2026-12-23): what only warns is kept with the approver's version."""
    async with env.owner.connect() as c:
        found = await c.execute(
            text(
                "SELECT findings::text FROM app.reply_drafts WHERE message_id = :m"
                " ORDER BY version DESC LIMIT 1"
            ),
            {"m": req.message_id},
        )
        return str(found.scalar_one())


async def test_the_api_approves_a_text_whose_numbers_the_snapshot_holds(genv: Env) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req, evidence(facts=[money(115000)]).to_json())
    resp = await genv.decide(sam, req.id, "approve", reply_text=CLEAN)
    assert resp.status_code == 200, resp.text


async def test_the_api_refuses_a_number_the_snapshot_lacks_with_a_422_and_stores_nothing(
    genv: Env,
) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req, evidence(facts=[money(115000)]).to_json())
    # CHANGED (owner ruling 2026-12-22): a quantity needs no evidence any more; the number the
    # snapshot lacks is an amount (the assertions are unchanged)
    edited = CLEAN.replace("the damaged goods", "the damaged goods and EUR 14.00 of freight")
    resp = await genv.decide(sam, req.id, "approve", reply_text=edited)
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["error"] == "reply_text_rejected"
    assert "amount_mismatch" in {f["check"] for f in body["findings"]}  # I6: EUR 14.00 is an amount
    await untouched(genv, req)


async def test_a_date_the_snapshot_lacks_is_kept_as_a_warning(
    genv: Env,
) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req, evidence(facts=[money(115000)]).to_json())
    edited = CLEAN.replace("Kind regards", "We will deliver on 20 January 2027. Kind regards")
    resp = await genv.decide(sam, req.id, "approve", reply_text=edited)
    assert resp.status_code == 200, resp.text
    assert "untraced_commitment" in await kept_warnings(genv, req)


@pytest.mark.parametrize("field", ["reply_text", "comment"])
async def test_a_nul_in_the_reply_text_or_the_comment_is_a_422_and_stores_nothing(
    genv: Env, field: str
) -> None:
    """I8: a NUL (U+0000) is refused before anything is stored, in both free-text fields."""
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req, evidence(facts=[money(115000)]).to_json())
    extra: dict[str, Any] = {"reply_text": CLEAN, "comment": "fine"}
    extra[field] = extra[field] + "\x00 tail"
    resp = await genv.decide(sam, req.id, "approve", **extra)
    assert resp.status_code == 422, resp.text
    await untouched(genv, req)


async def test_a_draft_without_a_snapshot_warns_naming_the_missing_evidence(
    genv: Env,
) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req, None)
    resp = await genv.decide(sam, req.id, "approve", reply_text=CLEAN)
    assert resp.status_code == 200, resp.text
    msg = await kept_warnings(genv, req)
    assert "evidence" in msg and "not available" in msg


async def test_an_approvers_edited_version_keeps_the_snapshot_of_the_agents_draft(
    genv: Env,
) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    snap = evidence(facts=[money(115000)]).to_json()
    await add_draft(genv, req, snap)
    resp = await genv.decide(sam, req.id, "approve", reply_text=CLEAN)
    assert resp.status_code == 200, resp.text
    async with genv.owner.connect() as c:
        rows = (
            await c.execute(
                text(
                    "SELECT version, status, evidence_snapshot FROM app.reply_drafts"
                    " WHERE message_id = :m ORDER BY version"
                ),
                {"m": req.message_id},
            )
        ).all()
    assert [(r[0], r[1]) for r in rows] == [(1, "superseded"), (2, "approved")]
    first, second = (r[2] if not isinstance(r[2], str) else json.loads(r[2]) for r in rows)
    assert first is not None
    assert second == first, "the edited version carries the snapshot of the draft it edits"


async def test_a_null_snapshot_does_not_open_the_amounts(genv: Env) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req, None)
    text_ = "Hello Anna, we credit EUR 14.00 to you. Kind regards"
    resp = await genv.decide(sam, req.id, "approve", reply_text=text_)
    assert resp.status_code == 422, resp.text
    await untouched(genv, req)


async def test_a_null_snapshot_with_a_text_without_any_number_passes_the_number_check(
    genv: Env,
) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req, None)
    resp = await genv.decide(
        sam,
        req.id,
        "approve",
        reply_text="Hello Anna, we are looking into your claim. Kind regards",
    )
    assert resp.status_code == 200, resp.text


async def test_a_snapshot_without_its_message_id_warns_for_a_text_with_a_number(
    genv: Env,
) -> None:
    """The product always writes the id; null or a missing key is no evidence."""
    sam = await genv.user(["supervisor"])
    base = evidence(facts=[money(115000)]).to_json()
    absent = {k: v for k, v in base.items() if k != "message_id"}
    for snap, stamp in ((absent, False), ({**base, "message_id": None}, False)):
        req = await genv.request()
        await add_draft(genv, req, snap, stamp=stamp)
        resp = await genv.decide(sam, req.id, "approve", reply_text=CLEAN)
        assert resp.status_code == 200, resp.text
        assert "not available" in await kept_warnings(genv, req)
    # control: the same snapshot with its message id is accepted
    req = await genv.request()
    await add_draft(genv, req, base)
    assert (await genv.decide(sam, req.id, "approve", reply_text=CLEAN)).status_code == 200
    assert "not available" not in await kept_warnings(genv, req)


NO_NUMBER = "Hello Anna, we are looking into your claim. Kind regards"


async def test_an_approval_whose_message_has_no_draft_is_checked_as_english_and_works(
    genv: Env,
) -> None:
    """Owner ruling 2026-12-22 (L2): no draft at all means the language "en"."""
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    resp = await genv.decide(sam, req.id, "approve", reply_text=NO_NUMBER)
    assert resp.status_code == 200, resp.text


async def test_a_stored_draft_with_an_unknown_language_is_refused_even_without_a_number(
    genv: Env,
) -> None:
    sam = await genv.user(["supervisor"])
    req = await genv.request()
    await add_draft(genv, req, evidence(facts=[money(115000)]).to_json(), language="xx")
    resp = await genv.decide(sam, req.id, "approve", reply_text=NO_NUMBER)
    assert resp.status_code == 422, resp.text
    assert "unknown_language" in {f["check"] for f in resp.json()["findings"]}
    await untouched(genv, req)
