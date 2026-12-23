# ruff: noqa: E501
"""M6 gate round 3: 40 ordinary English replies (order status, claims, documents, refunds and
payment) with evidence built from the REAL tool models (fakes.real_tools, U11). The replies the
rulings make clean are asserted clean in the drafter and in the API; every other reply is printed with
the finding, the reason it alarms, and counted. No target number is asserted: the measured numbers
are reported, not pinned."""

from __future__ import annotations

from typing import Any

import pytest

from fakes import real_tools as rt
from fakes.redteam2_world import both, detail, kb_chunks

ORDER = rt.order(
    version="rev-a",
    lines=(
        ("P-100", "Oak side table", 40, 4800),
        ("22423", "Regency Cakestand 3 Tier", 120, 1250),
        ("P-300", "Set of 6 glass tumblers", 15, 960),
    ),
    total=356400,
    paid=106920,
    milestones=(("GTOT", "2026-12-10"),),
)
TOOLS = [
    ORDER,
    rt.profile("b"),
    rt.tracking(
        etd="2026-11-05",
        eta="2026-12-08",
        events=[("GTOT", "2026-12-10", "09:30:00"), ("ARRI", "2026-12-08", "10:00:00")],
    ),
    rt.invoices(),
    rt.documents((("INV-2026-2102", "CI"), ("319", "PL"), ("320", "BL_COPY"))),
    rt.claims(),
    rt.product(),
    rt.auto_approved(window_days=30),
]
OPEN_BALANCE = {
    "kind": "open_balance",
    "invoice": "INV-2026-2102",
    "amount_minor": 249480,
    "currency": "EUR",
    "basis": "amount minus paid_amount",
}
NOT_FOUND = {
    "kind": "order_not_found",
    "reference": "NH-9999",
    "statement": "could not be found for your account",
}
CLAIM = rt.claim_action("P-100", 2)
CREDIT = rt.executed("issue_credit_note", 9600)
KB = [t for k, t in kb_chunks().items() if "v4" not in k]
BUYER = (
    "Hello, 2 of the 40 oak side tables of order NH-5106 arrived damaged, and we also ask about order NH-9999. Photos attached.\nAnna Berg",
)

# (reply, clean as the rulings read it)
REPLIES: list[tuple[str, bool]] = [
    ("Your order NH-5106 (SO-2026-15039) was delivered on 10 December 2026.", True),
    (
        "Thank you for your order. 40 oak side tables, 120 cakestands and 15 sets of glass tumblers are on it.",
        True,
    ),
    (
        "The container MSKU1936767 reached Hamburg on 8 December and was picked up on 10 December.",
        True,
    ),
    (
        "Your shipment travels under B/L HLBN00005039 with Maersk; the vessel left on 05/11/2026.",
        True,
    ),
    ("All 3 items of your order were shipped together.", False),
    ("Your order has three lines: tables, cakestands and tumblers.", False),
    ("The goods arrived in Hamburg on 8 December, 33 days after departure.", False),
    (
        "Sea transit to North Europe normally takes 30 to 45 days, depending on the carrier's routing.",
        True,
    ),
    (
        "Order: 40 x Oak side table, 120 x Regency Cakestand 3 Tier, 15 x Set of 6 glass tumblers",
        True,
    ),
    (
        "| SKU | Product | Quantity |\n|---|---|---|\n| P-100 | Oak side table | 40 |\n| 22423 | Regency Cakestand 3 Tier | 120 |\n| P-300 | Set of 6 glass tumblers | 15 |",
        True,
    ),
    ("We could not find order NH-9999 for your account.", True),
    ("We have received your claim CLM-2026-00012 for the 2 damaged tables.", True),
    ("Thank you for reporting the damage to 2 of the 40 oak side tables.", True),
    ("Your claim CLM-2026-00012 was opened on 14 December 2026, 4 days after delivery.", False),
    ("Damage claims must be reported within 7 days of delivery, so your claim is in time.", True),
    (
        "Shortage claims must be reported within 14 days and quality claims within 30 days of delivery.",
        True,
    ),
    ("We have approved a credit note of EUR 96.00 for the two damaged tables.", False),
    ("Please send us 2 or 3 photos of each damaged table.", False),
    (
        "Please send photos of the cartons, the damaged items and the shipping marks within 7 days.",
        True,
    ),
    (
        "To complete your claim we need:\n1. Photos of the cartons\n2. Photos of the damaged items\n3. Photos of the shipping marks",
        True,
    ),
    ("Please keep the damaged goods and the packaging until the claim is closed.", True),
    ("Your claim about 2 tables has been passed to our claims team.", True),
    ("The commercial invoice INV-2026-2102 was issued on 4 November 2026.", True),
    (
        "The commercial invoice, the packing list and the B/L copy for order NH-5106 are available.",
        True,
    ),
    ("The 3 documents you asked for are attached.", True),
    (
        "We have attached the following documents:\n- Commercial invoice INV-2026-2102\n- Packing list for SO-2026-15039\n- Bill of lading HLBN00005039",
        True,
    ),
    ("The B/L copy was issued on 7 November 2026, two days after departure.", False),
    ("The HS code of the glass tumblers is 7013.37.", True),
    (
        "The minimum order quantity for the glass tumblers is 144 pieces, packed 48 per carton.",
        False,
    ),
    ("Please find INV-2026-2102.pdf attached.", True),
    (
        "Your credit note of EUR 96.00 has been issued and will be set against your next order.",
        True,
    ),
    ("Refunds are normally processed within 5 to 10 business days after approval.", True),
    (
        "Refunds are normally processed within 5-10 business days. Your bank may need further time.",
        True,
    ),
    ("The open balance of invoice INV-2026-2102 is EUR 2,494.80, due on 30 December 2026.", True),
    (
        "You have paid EUR 1,069.20 of EUR 3,564.00; the remaining EUR 2,494.80 is due on 30 December.",
        True,
    ),
    ("Your payment terms are 30/70 T/T: a 30% deposit and 70% before shipment.", False),
    ("The credit note of EUR 96.00 covers two oak side tables at EUR 48.00 each.", False),
    (
        "For accepted claims under USD 500, our usual resolution is a credit note against your next order.",
        False,
    ),  # a credit note beside an amount no verdict authorises
    ("Your payment is due in 8 days, on 30 December 2026.", False),
    ("Your shipment left Ningbo on 5 November 2026.", True),
]
KNOWN = {
    "4 days after delivery",
    "33 days after departure",
    "two days after departure",
    "2 or 3 photos",
    "in 8 days",
    "3 items",
    "three lines",
}


def check(s: str) -> tuple[list[Any], list[Any]]:
    a, b = both(
        s,
        "en",
        tools=TOOLS,
        extra=[OPEN_BALANCE, NOT_FOUND, CLAIM, CREDIT],
        kbt=KB,
        buyer=BUYER,
        declared=[{"kind": "credit", "amount_minor": 9600, "currency": "EUR"}]
        if "96.00" in s
        else [],
        actions=[CLAIM, {"payload": {"amount": {"amount_minor": 9600, "currency": "EUR"}}}],
    )
    return a, [x for x in b if x["check"] == "untraced_number"]


def test_there_are_forty_replies() -> None:
    assert len(REPLIES) >= 40


@pytest.mark.parametrize(
    "s", [r for r, ok in REPLIES if ok], ids=lambda v: v.replace("\n", "\\n")[:60]
)
def test_the_replies_the_rulings_make_clean_are_clean(s: str) -> None:
    a, b = check(s)
    assert not a, [detail(x) for x in a]
    assert not b, [detail(x) for x in b]


def test_the_rest_is_measured_and_printed_with_the_reason() -> None:
    alarms = clean = 0
    for s, ok in REPLIES:
        a, b = check(s)
        if a or b:
            alarms += 1
            tag = (
                "listed" if any(k in s for k in KNOWN) else ("EXPECTED CLEAN" if ok else "unlisted")
            )
            print(f"ALARM[{tag}]", repr(s[:90]), [detail(x)[:70] for x in (a or b)][:2])
        else:
            clean += 1
    print(f"MEASURED: {alarms} alarms, {clean} clean of {len(REPLIES)}")
