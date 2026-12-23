"""M6 gate round 3, U11: the evidence of the tests is built from the REAL models of the tools
(`commerce_mcp.tools.models.*Out`, the policy verdict, the write-tool inputs), never by hand. A
field the model lacks cannot be in the evidence, because the model forbids extra keys.

Dumped as the product dumps a tool result: JSON mode, wire aliases."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

from commerce_mcp.tools import models as tm
from commerce_mcp.tools.write_models import ClaimLineIn
from common.money import Money
from policy.engine import PolicyVerdict


def eur(minor: int, cur: str = "EUR") -> Money:
    return Money(amount_minor=minor, currency=cur)


def dump(model: Any) -> dict[str, Any]:
    out: dict[str, Any] = model.model_dump(mode="json", by_alias=True)
    return out


def at(day: str, time: str = "09:30:00") -> datetime:
    return datetime.fromisoformat(f"{day}T{time}+00:00").astimezone(UTC)


def order(
    so_no: str = "SO-2026-15039",
    po_no: str | None = "NH-5106",
    *,
    lines: Sequence[tuple[str, str, int, int]] = (("P-100", "Oak side table", 40, 4800),),
    version: str = "rev-a",
    status: str = "DELIVERED",
    total: int | None = None,
    paid: int | None = None,
    milestones: Sequence[tuple[str, str]] = (("GTOT", "2026-12-10"),),
    consignee: str | None = "Nordhaus GmbH",
) -> dict[str, Any]:
    ls = [tm.OrderLineOut(sku=s, desc=d, qty=q, unit_price=eur(p)) for s, d, q, p in lines]
    t = total if total is not None else sum(q * p for _, _, q, p in lines)
    return dump(
        tm.OrderOut(
            so_no=so_no,
            po_no=po_no,
            status=status,  # type: ignore[arg-type]
            incoterm="CIF",
            lines=ls,
            totals=eur(t),
            paid=eur(t if paid is None else paid),
            refunded=eur(0),
            version=version,
            milestones=[
                tm.MilestoneOut(code=c, classifier="ACT", location="DEHAM", at=at(d))
                for c, d in milestones
            ],
            ship_to_country="DE",
            consignee=consignee,
        )
    )


def profile(buyer_id: str = "b", payment_terms: str = "30/70 T/T") -> dict[str, Any]:
    return dump(
        tm.BuyerProfileOut(
            buyer_id=buyer_id,
            company="Nordhaus GmbH",
            country="DE",
            currency="EUR",
            payment_terms=payment_terms,
            lc_capable=False,
            default_incoterm="CIF",
            account_flags=[],
        )
    )


def tracking(
    etd: str | None = "2026-11-05",
    eta: str | None = "2026-12-08",
    status: str = "DELIVERED",
    containers: Sequence[str] = ("MSKU1936767",),
    events: Sequence[tuple[str, str, str]] = (),
) -> dict[str, Any]:
    return dump(
        tm.TrackingOut(
            mode="SEA_LCL",
            carrier="MAERSK",
            bl_no="HLBN00005039",
            container_nos=list(containers),
            pol="CNNGB",
            pod="DEHAM",
            etd=date.fromisoformat(etd) if etd else None,
            eta=date.fromisoformat(eta) if eta else None,
            status=status,  # type: ignore[arg-type]
            events=[
                tm.TrackingEventOut.model_validate(
                    {
                        "eventType": "EQUIPMENT",
                        "eventCode": c,
                        "classifier": "ACT",
                        "location": "NLRTM",
                        "at": at(d, t),
                    }
                )
                for c, d, t in events
            ],
        )
    )


def invoices(
    number: str = "INV-2026-2102", amount: int = 356400, paid: int = 106920, due: str = "2026-12-30"
) -> dict[str, Any]:
    return dump(
        tm.InvoicesOut(
            invoices=[
                tm.InvoiceOut(
                    type="CI",
                    number=number,
                    amount=eur(amount),
                    due_date=date.fromisoformat(due),
                    paid_amount=eur(paid),
                    status="partial",
                )
            ]
        )
    )


def documents(ids: Sequence[tuple[str, str]] = (("318", "CI"),)) -> dict[str, Any]:
    return dump(
        tm.DocumentsOut(
            documents=[
                tm.DocumentOut(doc_id=i, type=t, issued_at=at("2026-11-04"))  # type: ignore[arg-type]
                for i, t in ids
            ]
        )
    )


def product(
    sku: str = "P-300",
    description: str = "Set of 6 glass tumblers",
    moq: int = 144,
    hs_code: str = "7013.37",
) -> dict[str, Any]:
    return dump(
        tm.ProductOut(
            sku=sku,
            description=description,
            hs_code=hs_code,
            moq=moq,
            carton_qty=48,
            certifications=["LFGB"],
        )
    )


def claims(claim_id: str = "CLM-2026-00012", amount: int = 9600) -> dict[str, Any]:
    return dump(
        tm.ClaimsOut(
            claims=[
                tm.ClaimOut(
                    claim_id=claim_id,
                    type="damage",
                    status="approved",
                    amount=eur(amount),
                    opened_at=at("2026-12-14", "08:12:00"),
                )
            ]
        )
    )


def auto_approved(window_days: int = 30, total: int = 0) -> dict[str, Any]:
    return dump(tm.AutoApprovedTotalOut(total=eur(total), window_days=window_days))


def verdict(
    eligible: int | None = 9600, cur: str = "EUR", policy_id: str = "claims_refunds"
) -> dict[str, Any]:
    computed: dict[str, Any] = {} if eligible is None else {"eligible_amount": eur(eligible, cur)}
    return dump(
        PolicyVerdict(
            policy_id=policy_id,
            policy_version="1",
            decision="needs_approval",
            approvers=frozenset({"supervisor"}),
            approval_level="supervisor",
            rule_ids=("REF-SUPERVISOR-BAND",),
            computed=computed,
        )
    )


def claim_action(sku: str, qty: int, so_no: str = "SO-2026-15039") -> dict[str, Any]:
    """A proposed `create_claim` of the approval request: the lines are checked against the order
    by our service (U10), so their quantities are goods evidence."""
    line = ClaimLineIn(sku=sku, qty_affected=qty)
    return {"action_type": "create_claim", "payload": {"so_no": so_no, "lines": [dump(line)]}}


def executed(action_type: str, minor: int, cur: str = "EUR") -> dict[str, Any]:
    return {"action_type": action_type, "amount_minor": minor, "currency": cur}
