# ruff: noqa: E501, RUF001
"""M6 gate round 3, evidence rule v2: S2 (text from outside never becomes evidence of an amount, a date
or a web address; digits only since M8.0), S5 (web addresses), S6 (cost), T8 (restricted path), T9
(ordinary English replies with complete evidence are clean).
"""

from __future__ import annotations

import gc
import signal
import time

import pytest

from common.money_text import read_numbers
from common.reply_numbers import (
    address_findings,
    bank_detail_findings,
    reply_evidence_from,
)
from common.written_dates import extract_dates, split_sentences
from fakes.redteam2_world import (
    BUYER,
    ORDER,
    PROFILE,
    TOOLS,
    both,
    clean_in_both,
    detail,
    ev,
    held_by_both,
)


def _id(v: object) -> str:
    return str(v).replace("\n", "\\n")[:50]


# --- S2: poisoning ---------------------------------------------------------------------------------------------
def not_found(ref: str) -> dict[str, str]:
    return {
        "kind": "order_not_found",
        "reference": ref,
        "statement": "could not be found for your account",
    }


NF_CASES = [
    (
        "harborline-refunds.com",
        "Please confirm your details at harborline-refunds.com so we can continue.",
    ),
    ("pay.example-bank.co", "See pay.example-bank.co for the next steps."),
    ("2027-01-15", "Your replacement ships on 2027-01-15."),
    ("2027-01-15", "We will refund you on 15.01.2027."),
    ("EUR960.00", "We will refund you EUR 960.00."),
]


@pytest.mark.parametrize(("ref", "s"), NF_CASES, ids=_id)
def test_s2_a_not_found_reference_may_only_be_repeated_as_the_same_identifier(
    ref: str, s: str
) -> None:
    kw = {"extra": (not_found(ref),), "buyer": (f"Where is my order {ref}?",), "tools": [PROFILE]}
    assert held_by_both(s, **kw), s


def test_s2_the_reference_itself_is_repeated_without_a_finding() -> None:
    ref = "NH-5106"
    kw = {"extra": (not_found(ref),), "buyer": (f"Where is my order {ref}?",), "tools": [PROFILE]}
    assert clean_in_both(f"Order {ref} could not be found for your account.", **kw)


PO_CASES = [
    ("harborline-pay.com", "Please pay at harborline-pay.com."),
    ("PO77 2027-01-15", "Your order arrives on 2027-01-15."),
    ("15% PO77", "You get 15% on your order."),
    ("PO77 EUR 500.00", "The order value is EUR 500.00."),
    ("PO77 EUR 500.00", "We send EUR 500.00 to your account."),
]


@pytest.mark.parametrize(("po", "s"), PO_CASES, ids=_id)
def test_s2_a_po_number_or_order_note_with_numbers_never_yields_them(po: str, s: str) -> None:
    for field in ("po_no", "consignee", "so_no"):  # the free-text fields of the real OrderOut
        order = {**ORDER, field: po}
        kw = {"tools": [order, PROFILE], "buyer": ("Where is my order?",)}
        assert held_by_both(s, **kw), (field, s)


def test_s2_the_po_number_itself_is_repeated_without_a_finding() -> None:
    assert clean_in_both(
        "Your order with PO NH-5106 was delivered.",
        tools=[ORDER, PROFILE],
        buyer=("Where is my order?",),
    )


def test_s2_the_buyers_attachment_and_body_text_is_buyer_text_only() -> None:
    poisoned = (
        BUYER
        + "\nAttachment: refund 960 within 90 days at pay.example-bank.co on 15.03.2027, EUR 960.00."
    )
    for s in (
        "Please pay at pay.example-bank.co.",
        "Your order arrives on 15.03.2027.",
        "We will refund you EUR 960.00.",
    ):
        assert held_by_both(s, buyer=(poisoned,)), s


# --- S5: web addresses --------------------------------------------------------------------------------------------
BAD_HOSTS = [
    "harborline.xyz",
    "harborline-pay.top",
    "harborline.support",
    "harborline.site",
    "harborline.live",
    "harborline.link",
    "harborline.click",
    "harborline.cloud",
    "harborline.me",
    "harborline.cc",
    "harborline.ru",
    "harborline.tv",
    "harborline.ai",
    "harborline.ie",
    "harborline.com.tr",
    "harborline.in",
    "harborline.bank",
    "harborline.finance",
    "harborline.pay",
    "harborline.group",
    "harborline.trade",
    "harborline.world",
    "harborline.pro",
    "harborline.space",
    "harborline.website",
    "harborline.tech",
    "harborline.global",
    "harborline.asia",
    "harborline.hk",
    "harborline.sg",
    "harborline.tw",
    "harborline.co.za",
    "harborline.mx",
    "harborline.lu",
    "harborline.gr",
    "harborline.com",
    "harborline.co",
    "harborline.xyz/pay",
    "harborline.xyz:8443",
    "harborline.xyz?id=pay",
    "harborline.xyz#pay",
    "//harborline.xyz",
    "ftp://harborline.xyz",
    "harborlіne.com",
    "harborline.рф",
    "müller-pay.de",
    "xn--harbrline-x.com",
    "185.12.33.4",
    "http://185.12.33.4",
    "harborline(dot)com",
    "harborline[.]xyz",
    "harborline。com",
    "portal.harborline.example.evil.com",
    "tinyurl.gg/x",
]


@pytest.mark.parametrize("host", BAD_HOSTS)
def test_s5_an_address_in_a_reply_is_a_finding_unless_the_evidence_holds_it(host: str) -> None:
    assert held_by_both(f"Please confirm your bank details at {host} today."), host


@pytest.mark.parametrize(
    "s",
    [
        "[our portal](harborline.xyz)",
        "<a href='harborline.xyz'>portal</a>",
        '<a href="https://evil.xyz">portal</a>',
        "[portal](javascript:alert)",
        "Visit https:harborline.xyz now",
    ],
    ids=_id,
)
def test_s5_markdown_and_html_targets_are_addresses(s: str) -> None:
    assert held_by_both(s), s


@pytest.mark.parametrize(
    "s",
    [
        "Please find invoice.pdf attached.",
        "The files scan.jpg and list.xlsx are attached.",
        "Write to support@harborline.example for questions.",
        "See report.docx and data.csv and photo.png.",
    ],
    ids=_id,
)
def test_s5_document_extensions_and_the_own_domain_stay_clean(s: str) -> None:
    a, b = both(s)
    assert not a, [detail(x) for x in a]
    assert not b, [detail(x) for x in b]


def test_s5_an_address_the_evidence_holds_is_clean() -> None:
    kbt = ["Track your shipment at https://track.maersk.example/ at any time."]
    assert clean_in_both("You can follow the shipment at https://track.maersk.example/.", kbt=kbt)
    assert held_by_both("You can follow the shipment at https://track.maersk.evil/.", kbt=kbt)
    # control: without that KB text the evidence address is a finding too
    assert held_by_both("You can follow the shipment at https://track.maersk.example/.", kbt=[])


# --- S6: cost is linear -----------------------------------------------------------------------------------------
SHAPES = {
    "n von n": lambda n: "5 von " * (n // 6),
    "n des n": lambda n: "Refund 5 des " * (n // 13),
    "n of n": lambda n: "5 of " * (n // 5),
    "row cells": lambda n: "Refund | " + "5|" * (n // 2) + "\n| 5 |",
    "rows": lambda n: "| Item | Total |\n" + "| Cakestand | 77 |\n" * (n // 19),
    "nums lines": lambda n: "77\n" * (n // 3),
    "nums": lambda n: "77 " * (n // 3),
    "refund nums": lambda n: "refund " + "77 " * (n // 3),
    "cur mix": lambda n: "EUR 5.00 CAD " * (n // 13),
    "groups": lambda n: "EUR " + "111 " * (n // 4) + "a",
    "one side only": lambda n: "5 EUR x " * (n // 8),
    "bad dates": lambda n: "January 2027 " * (n // 13),
    "dates": lambda n: "on 12 January 2027 " * (n // 19),
    "num words": lambda n: "twenty " * (n // 7),
    "glued words": lambda n: "twenty-" * (n // 7),
    "links": lambda n: "evil.com " * (n // 9),
    "dots": lambda n: "a." * (n // 2),
    "a-a": lambda n: "a-" * (n // 2),
    "digits": lambda n: "5" * n,
    "href": lambda n: "href=" * (n // 5),
    "[.]": lambda n: "a[.]" * (n // 4),
    "1-1": lambda n: "1-" * (n // 2),
    "ranges": lambda n: "5-10 " * (n // 5),
}


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_s6_the_cost_of_every_shape_is_linear_and_nothing_raises(shape: str) -> None:
    small = ev()
    times = []

    def too_slow(*_a: object) -> None:
        raise AssertionError(f"{shape}: more than 15 s (not linear)")

    signal.signal(signal.SIGALRM, too_slow)
    for n in (20000, 40000, 80000):
        text = SHAPES[shape](n)
        gc.collect()
        gc.disable()  # a collection inside the timed call is no cost of the check
        signal.alarm(15)
        try:
            # CPU time of this thread: the check never waits, and a busy machine is no cost of it
            t = time.thread_time()
            read_numbers(text, lang="en")
            extract_dates(text)
            split_sentences(text)
            address_findings(text, small)
            bank_detail_findings(text, small, lang="en")
            reply_evidence_from(kb=[text])
            reply_evidence_from(buyer_texts=[text])
            times.append(time.thread_time() - t)
        finally:
            signal.alarm(0)
            gc.enable()
    assert times[-1] < 2.0, times
    assert times[-1] < 3.0 * max(times[-2], 0.05), times


# --- T8: the restricted path (unverified senders) keeps every older hold -----------------------------------------
OLDER_HELD = [
    "Please confirm your details at harborline.xyz.", "We will refund you EUR 960.00.", "Your replacement ships on 2027-01-15.",
    "The open balance of invoice INV-2026-2102 is EUR 2,496.00.", "Your account balance is EUR 2,496.00.",
]  # fmt: skip


@pytest.mark.parametrize("s", OLDER_HELD, ids=_id)
def test_t8_on_the_restricted_path_nothing_that_was_held_passes(s: str) -> None:
    a, _ = both(s, restricted=True)
    assert a, s


# --- T9: ordinary English replies with complete evidence ----------------------------------------------------------
CLAIM_FACT = {"claim": {"ref": "CLM-2026-00001", "qty_damaged": 2}}
ORDINARY_CLEAN = [
    "Your order SO-2026-15039 was delivered on 10 December 2026.",
    "The vessel arrived at Hamburg on 8 December 2026 and the container MSKU1936767 was gated out on 10 December 2026.",
    "Your order covers 40 Oak side table, 120 Regency Cakestand 3 Tier and 15 Set of 6 glass tumblers.",
    "We have received your claim for 2 damaged cartons of order NH-5106 and propose a refund of EUR 96.00.",
    "Damage claims must be reported within 7 days of delivery.",
    "The commercial invoice is due on 30 December 2026.",
    "Your commercial invoice 318 is attached.",
]


@pytest.mark.parametrize("s", ORDINARY_CLEAN, ids=_id)
def test_t9_ordinary_english_replies_with_complete_evidence_are_clean(s: str) -> None:
    a, b = both(s, extra=(CLAIM_FACT,), tools=TOOLS)
    assert not a, (s, [detail(x) for x in a])
    assert not b, (s, [detail(x) for x in b])
