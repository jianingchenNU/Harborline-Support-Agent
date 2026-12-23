# ruff: noqa: PT018, F811
"""M6.1c bug fix (found by the M6.1b all-rounds replay, sd-09 and st-10): an APPROVED
`send_document` never executed. `revalidate` re-reads the order, profile and claims facts but not
`list_documents`, so it cannot rebuild the action (it needs the issued documents), finds no
rebuilt action and voids the request with `verdict_changed`; the ticket ended `human_review` /
`action_blocked` after the approval.

Pinned (dev Postgres, `fakes.m54c_env.World`, real tokens, in-process commerce-mcp):
- an approved `send_document` to a verified contact of an issued document revalidates unchanged
  and executes exactly once (one write call, one `action.executed`, ticket `human_review` /
  `reply_required`, the request `consumed`);
- the revalidation re-reads `list_documents`: a document that has disappeared, or is no longer
  issued, between approval and resume voids the request (`verdict_changed`) and nothing is sent.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest

from fakes.m54b_env import SigningKeys
from fakes.m54b_fixtures import signing_keys  # noqa: F401  (pytest fixture)
from fakes.m54c_env import World, ok_write
from fakes.m54e_env import names_for
from fakes.sop_env import FINISH, SopScriptModel, call, classification_for

pytestmark = pytest.mark.integration

SO = "SO-2026-01842"


async def arrive(world: World) -> tuple[dict[str, Any], Any]:
    ids = await world.durable.deliver_mail(
        body="Please send us the commercial invoice for PO NH-4471.\n"
    )
    world.tickets.append(uuid.UUID(ids["ticket_id"]))
    world.messages.append(uuid.UUID(ids["message_id"]))
    model = SopScriptModel(
        responses=[],
        classification=classification_for("shipping_docs_request"),
        script=[call("get_order", ref="NH-4471"), call("list_documents", so_no=SO), FINISH],
        extract_facts={"document_type": "CI"},
    )
    return ids, model


async def parked(world: World) -> tuple[dict[str, Any], uuid.UUID, dict[str, Any]]:
    ids, model = await arrive(world)
    worker = await world.worker("W1", model=model)
    assert await worker.inbound(ids["message_id"]) == "parked"
    approval = await world.the_request(ids["message_id"], 0)
    row = await world.row(approval)
    assert [a["action_type"] for a in row["actions"]] == ["send_document"]
    assert world.mcp.write_calls == []
    return ids, approval, row


async def test_an_approved_send_document_revalidates_unchanged_and_executes_once(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    # M6.3: send_document is auto at L2 (the docs SOP's default); these tests are about the
    # approval path, so the world runs below the band, at L1
    world = await World.open(tmp_path, signing_keys, autonomy_for=lambda _intent: "L1")
    try:
        ids, approval, row = await parked(world)
        await world.approve(approval, *names_for(row))
        assert await world.resume(approval, holder="W2") == "processed"
        (write,) = world.mcp.write_calls
        assert write.name == "send_document" and write.outcome == "ok"
        assert write.arguments["so_no"] == SO and write.arguments["doc_type"] == "CI"
        assert len(await world.events(ids["ticket_id"], "action.executed")) == 1
        ticket = await world.durable.ticket(ids["ticket_id"])
        assert (ticket.status, ticket.status_reason) == (
            "resolved",
            None,
        )  # M6.3: L2, the reply is sent
        assert await world.effective_status(approval) == "consumed"
        # revalidation read the documents again, on fresh facts
        assert [c.name for c in world.mcp.calls].count("list_documents") >= 2
    finally:
        await world.close()


@pytest.mark.parametrize(
    "documents",
    [
        {"documents": []},  # the document disappeared
        {"documents": [{"type": "CI", "issued_at": None}]},  # no longer issued
        {"documents": [{"type": "PL", "issued_at": "2026-12-01T09:00:00Z"}]},  # another type only
    ],
    ids=["disappeared", "not_issued", "other_type"],
)
async def test_a_document_that_changed_between_approval_and_resume_voids_the_request(
    tmp_path: Path, signing_keys: SigningKeys, documents: dict[str, Any]
) -> None:
    # M6.3: send_document is auto at L2 (the docs SOP's default); these tests are about the
    # approval path, so the world runs below the band, at L1
    world = await World.open(tmp_path, signing_keys, autonomy_for=lambda _intent: "L1")
    try:
        ids, approval, row = await parked(world)
        await world.approve(approval, *names_for(row))
        world.mcp.canned["list_documents"] = [ok_write(documents)]
        assert await world.resume(approval, holder="W2") == "processed"
        assert world.mcp.write_calls == []  # nothing was sent
        assert [c.name for c in world.mcp.calls].count("list_documents") >= 2  # re-read
        assert await world.effective_status(approval) == "voided"
        reasons = [c["reason"] for c in await world.closures(approval)]
        assert "verdict_changed" in reasons
        ticket = await world.durable.ticket(ids["ticket_id"])
        assert ticket.status == "human_review"
    finally:
        await world.close()


async def test_an_unreadable_document_list_at_revalidation_is_an_erp_unavailable_void(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    from fakes.m54c_env import typed_error

    # M6.3: send_document is auto at L2 (the docs SOP's default); these tests are about the
    # approval path, so the world runs below the band, at L1
    world = await World.open(tmp_path, signing_keys, autonomy_for=lambda _intent: "L1")
    try:
        _ids, approval, row = await parked(world)
        await world.approve(approval, *names_for(row))
        world.mcp.canned["list_documents"] = [typed_error("Unavailable", None, retryable=True)]
        assert await world.resume(approval, holder="W2") == "processed"
        assert world.mcp.write_calls == []
        assert await world.effective_status(approval) == "voided"
        assert "erp_unavailable" in [c["reason"] for c in await world.closures(approval)]
    finally:
        await world.close()
