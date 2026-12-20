"""Helpers of the M5.4e tests (claim first, overpayment facts read by code): scripted mails over
the M5.4c world (`fakes.m54c_env.World`)."""

from __future__ import annotations

import uuid
from typing import Any

from fakes.m52b_claims_env import buyer_facts, claim_script
from fakes.m54c_env import ROLES, SO, World
from fakes.mcp_write_env import eur
from fakes.sop_env import SopScriptModel, classification_for

MONEY_ACTIONS = ("issue_credit_note", "issue_refund")


def overpayment_model(*, resolution: str = "refund") -> SopScriptModel:
    """The scripted model of a REF-01 overpayment mail: the reads a claims SOP needs (NO
    `get_invoice`: that is read by code, D-OVERPAY) and the buyer's statements."""
    return SopScriptModel(
        responses=[],
        classification=classification_for("refund_request"),
        script=claim_script(),
        extract_facts=buyer_facts(
            0, resolution=resolution, claim_type="overpayment", claim_lines=[]
        ),
    )


async def overpayment_mail(world: World, amount: str) -> tuple[dict[str, Any], SopScriptModel]:
    ids = await world.durable.deliver_mail(
        body=f"Hello,\n\nWe paid twice for PO NH-4471: please refund EUR {amount}.\n"
    )
    world.tickets.append(uuid.UUID(ids["ticket_id"]))
    world.messages.append(uuid.UUID(ids["message_id"]))
    return ids, overpayment_model()


def names_for(row: dict[str, Any]) -> list[str]:
    """The Background users ("sam", "fei", "lee") that hold the roles the request requires."""
    by_role = {roles[0]: name for name, roles in ROLES.items()}
    return [by_role[r] for r in sorted(row["approvers_required"])]


def money_actions(row: dict[str, Any]) -> list[dict[str, Any]]:
    return [a for a in row["actions"] if a["action_type"] in MONEY_ACTIONS]


def calls_named(world: World, name: str) -> list[Any]:
    return [c for c in world.mcp.calls if c.name == name]


__all__ = [
    "MONEY_ACTIONS",
    "SO",
    "calls_named",
    "eur",
    "money_actions",
    "names_for",
    "overpayment_mail",
    "overpayment_model",
]
