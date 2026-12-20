"""Test kit of M5.2b: a claim of the fake order as a run sees it, with the typed tool results the
test controls and the damage photos the mail carries as stored attachment rows.

`arm_claim(mcp, ...)` arms `get_order` / `get_buyer_profile` / `get_fx_rate` as
`fakes.m52b_env.arm_order` does and also `get_claims`, `get_refund_history` and
`get_shipment_tracking` (shapes of contracts/mcp-tools.md "Read tools"); every other tool stays
the real server over the FakeErpAdapter. Nothing here calls a write tool: `RecordingMcp` raises
`WriteToolReachedMcp` for one.

The order is `SO-2026-01842` of `fakes.m52b_env`: P-100 100 x EUR 50.00 and P-200 200 x EUR
30.00, paid EUR 3,300.00, refunded 0, version 7. One EUR is USD 1.10 unless a test says another
rate. So 3 x P-100 = EUR 150.00 = USD 165.00, 12 x P-100 = EUR 600.00 = USD 660.00.

`process_claim` is `fakes.sop_env.process_ticket` plus `photos`: attachment rows (as the
`normalize` node stores them) added to the delivered message before the worker runs.
"""

from __future__ import annotations

import hashlib
import importlib
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from common.tickets.models import Attachment
from fakes.eml import build_eml
from fakes.intake_env import IntakeEnv
from fakes.m52b_env import arm_order
from fakes.sop_env import (
    FINISH,
    SO,
    RecordingMcp,
    SopRun,
    SopScriptModel,
    call,
    classification_for,
    ok_result,
    run_sop_pipeline,
)

BUYER = "B-10421"
POD = "DKAAR"
CLAIM_ID = "CLM-2026-0007"
DAMAGE_SUMMARY: dict[str, str] = {"category": "damage", "description": "crushed corner"}
BODY = "Hello,\n\nPallet 3 of PO NH-4471 arrived crushed; the photos are attached.\n"
DESCRIPTION = "Pallet 3 arrived crushed, three oak side tables are broken"
DELIVERED_AT = "2026-12-14T09:00:00Z"  # two days before the run's clock (2026-12-16)


def claim_row(
    *,
    claim_id: str = CLAIM_ID,
    type_: str = "damage",
    status: str = "submitted",
    opened_at: str = "2026-12-15T09:00:00Z",
) -> dict[str, Any]:
    return {
        "claim_id": claim_id,
        "type": type_,
        "status": status,
        "amount": {"amount_minor": 0, "currency": "EUR"},  # the ERP's stored amount is not used
        "opened_at": opened_at,
    }


def tracking_body(delivered_at: str | None) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    if delivered_at is not None:
        events.append(
            {
                "eventType": "EQUIPMENT",
                "eventCode": "GTOT",
                "classifier": "ACT",
                "location": POD,
                "at": delivered_at,
            }
        )
    return {
        "mode": "sea",
        "carrier": "Maersk",
        "bl_no": "HLBN26110457",
        "container_nos": ["MSKU1234567"],
        "pol": "CNSHA",
        "pod": POD,
        "etd": "2026-10-01",
        "eta": "2026-12-01",
        "status": "DELIVERED",
        "events": events,
    }


def arm_claim(
    mcp: RecordingMcp,
    *,
    status: str = "DELIVERED",
    flags: Sequence[str] = (),
    claims: Sequence[dict[str, Any]] = (),
    delivered_at: str | None = DELIVERED_AT,
    fx_rate: str = "1.10",
) -> None:
    arm_order(mcp, status=status, flags=flags)
    mcp.override["get_fx_rate"] = lambda _i, _a: ok_result({"rate": fx_rate, "as_of": "2026-12-20"})
    mcp.override["get_claims"] = lambda _i, _a: ok_result({"claims": list(claims)})
    mcp.override["get_refund_history"] = lambda _i, _a: ok_result({"refunds": []})
    mcp.override["get_shipment_tracking"] = lambda _i, _a: ok_result(tracking_body(delivered_at))


def claim_script(*, skip: Sequence[str] = ()) -> list[Any]:
    """The reads a claims SOP needs, in the order a model would make them."""
    steps: list[tuple[str, dict[str, Any]]] = [
        ("get_order", {"ref": "NH-4471"}),
        ("get_buyer_profile", {}),
        ("get_fx_rate", {"from": "EUR", "to": "USD"}),
        ("get_claims", {"so_no": SO}),
        ("get_shipment_tracking", {"so_no": SO}),
        ("get_refund_history", {"so_no": SO}),
    ]
    return [call(name, **args) for name, args in steps if name not in skip] + [FINISH]


def buyer_facts(
    qty: int = 3,
    *,
    sku: str = "P-100",
    resolution: str = "unspecified",
    description: str = DESCRIPTION,
    **more: Any,
) -> dict[str, Any]:
    """What `sop_extract` returns for a claim: statements of the buyer."""
    return {
        "claim_description": description,
        "claim_lines": [{"sku": sku, "qty_affected": qty}],
        "requested_resolution": resolution,
        **more,
    }


@dataclass(frozen=True)
class Photo:
    """One stored attachment row of the delivered message."""

    mime: str = "image/jpeg"
    summary: dict[str, Any] | None = field(default_factory=lambda: dict(DAMAGE_SUMMARY))
    # `summary=None`: the vision call failed
    quarantined: bool = False
    digest: str | None = None  # None: a fresh sha256 per photo

    def row(self, message_id: UUID, n: int) -> Attachment:
        digest = self.digest or hashlib.sha256(f"photo-{uuid.uuid4().hex}-{n}".encode()).hexdigest()
        return Attachment(
            message_id=message_id,
            filename=f"photo{n}.jpg",
            mime=self.mime,
            size=1024,
            uri=None,
            sha256=digest,
            vision_summary=self.summary,
            quarantined=self.quarantined,
        )


def damage_photos(count: int) -> list[Photo]:
    return [Photo() for _ in range(count)]


async def add_photos(intake: IntakeEnv, message_id: str | UUID, photos: Sequence[Photo]) -> None:
    async with intake.factory() as session:
        for n, photo in enumerate(photos, start=1):
            session.add(photo.row(UUID(str(message_id)), n))
        await session.commit()


async def process_claim(
    intake: IntakeEnv,
    mcp: RecordingMcp,
    *,
    intent: str = "damage_claim",
    script: list[Any] | None = None,
    facts: dict[str, Any] | None = None,
    photos: int | Sequence[Photo] = 2,
    body: str = BODY,
) -> SopRun:
    """Deliver Anna Berg's verified mail classified as `intent`, store `photos` on it (an int =
    that many distinct damage photos), run the worker job and return what happened."""
    stored = damage_photos(photos) if isinstance(photos, int) else list(photos)
    model = SopScriptModel(
        responses=[],
        classification=classification_for(intent),
        script=script if script is not None else claim_script(),
        extract_facts=buyer_facts() if facts is None else facts,
    )
    raw = build_eml(
        message_id=f"<claim-{uuid.uuid4().hex}@nordhavn.example>",
        subject=f"Claim {intent}",
        body=body,
    )
    response = await intake.deliver(raw)
    assert response.status_code == 200, response.text
    ids: dict[str, Any] = response.json()
    await add_photos(intake, ids["message_id"], stored)
    result = await run_sop_pipeline(intake, ids["message_id"], model=model, mcp=mcp)
    assert len(await intake.attachments_of(ids["message_id"])) == len(stored)  # the run kept them
    return SopRun(
        ids=ids,
        result=result,
        model=model,
        mcp=mcp,
        ticket=await intake.ticket(ids["ticket_id"]),
        events=await intake.events_of(ids["ticket_id"]),
    )


def gate_decision(run: SopRun, action: dict[str, Any]) -> Any:
    risk_gate: Any = importlib.import_module("agent.nodes.risk_gate")
    return risk_gate.decide(action, run.result.state)


__all__ = [
    "BODY",
    "BUYER",
    "CLAIM_ID",
    "DAMAGE_SUMMARY",
    "DELIVERED_AT",
    "DESCRIPTION",
    "Photo",
    "add_photos",
    "arm_claim",
    "buyer_facts",
    "claim_row",
    "claim_script",
    "damage_photos",
    "gate_decision",
    "process_claim",
    "tracking_body",
]
