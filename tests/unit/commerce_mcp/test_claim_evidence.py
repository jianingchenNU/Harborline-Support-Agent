# ruff: noqa: PT018
"""M3.8: the claim decision counts the photos of the TICKET (`commerce_mcp.evidence`), never the
`evidence_uris` of the claim and never anything the caller sends.

Assumed seam: `Deps(..., evidence=<PhotoEvidenceReader>)` (default: a reader that counts 0), built
by `WriteEnv(evidence=...)`; `PhotoEvidenceReader.count(*, ticket_id, acting_buyer_id) -> int`;
`FakePhotoEvidenceReader(counts: dict[tuple[str, str], int])` keyed (ticket id, acting buyer id).

Policy (packages/policy/.../claims_refunds.yaml): `CLM-EVIDENCE-PHOTOS`: claim_type damage and
`evidence_photos_count < 1` -> needs_info; `CLM-AUTO-BAND-USD200`: usd(eligible) <= 200 and
usd(auto_approved_last_30d + eligible) <= 600 -> auto_approve. A damage claim of 12 mugs is
EUR 96.00 = USD 103.68 (1 EUR = 1.08 USD), inside the band; the token-free execution still
needs the tool on the auto-execution allowlist (G9, empty by default)."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest

from fakes.mcp_write_env import BUYER, SO, TICKET, WriteEnv, eur

ALLOW = {"issue_credit_note"}
BAND = "CLM-AUTO-BAND-USD200"
NEEDS_PHOTOS = "CLM-EVIDENCE-PHOTOS"
EVIDENCE_NAMES = {
    "evidence",
    "evidence_photos_count",
    "photo_count",
    "photos",
    "photo_evidence",
    "evidence_count",
}


def _fake(counts: dict[tuple[str, str], int]) -> Any:
    return importlib.import_module("commerce_mcp.evidence").FakePhotoEvidenceReader(counts)


class RecordingReader:
    """A reader that records its calls; `count` answers `value` or raises `error`."""

    def __init__(self, value: Any = 0, error: Exception | None = None) -> None:
        self.value = value
        self.error = error
        self.calls: list[tuple[str, str]] = []

    async def count(self, *, ticket_id: str, acting_buyer_id: str) -> int:
        self.calls.append((ticket_id, acting_buyer_id))
        if self.error is not None:
            raise self.error
        return int(self.value)


async def _damage_credit(env: WriteEnv, key: str = "K-dmg") -> dict[str, Any]:
    claim = await env.open_claim(f"{key}-claim", qty=12, claim_type="damage")  # EUR 96.00
    return await env.credit_args(key, eur("96.00"), claim_id=claim)


def _decisions(env: WriteEnv, key: str) -> list[tuple[str, list[str]]]:
    return [(e.decision, list(e.rule_ids)) for e in env.audit() if e.idempotency_key == key]


# --- the count reaches the policy --------------------------------------------------------------
async def test_two_photos_on_the_ticket_auto_approve_a_small_damage_claim(tmp_path: Path) -> None:
    env = WriteEnv(
        tmp_path, auto_execute=ALLOW, evidence=_fake({(TICKET, BUYER): 2})
    )  # feature 06: "with 2 photos"
    out = await env.ok("issue_credit_note", await _damage_credit(env))
    assert out["amount"] == {"amount_minor": 9600, "currency": "EUR"}
    (note,) = await env.credit_notes()
    assert note["amount"]["amount_minor"] == 9600
    (decision, rules) = _decisions(env, "K-dmg")[-1]
    assert decision == "auto_approve" and BAND in rules


@pytest.mark.parametrize("photos", [0])
async def test_no_photo_on_the_ticket_is_needs_info(tmp_path: Path, photos: int) -> None:
    env = WriteEnv(tmp_path, auto_execute=ALLOW, evidence=_fake({(TICKET, BUYER): photos}))
    error = await env.err("issue_credit_note", await _damage_credit(env))
    assert error["type"] == "PolicyRejected"
    assert error["details"]["decision"] == "needs_info"
    assert NEEDS_PHOTOS in error["details"]["rule_ids"]
    assert await env.credit_notes() == []


async def test_one_photo_meets_the_policy_minimum(tmp_path: Path) -> None:
    # `evidence_photos_count < 1` is the rule: one photo is enough for the policy
    env = WriteEnv(tmp_path, auto_execute=ALLOW, evidence=_fake({(TICKET, BUYER): 1}))
    await env.ok("issue_credit_note", await _damage_credit(env))
    assert _decisions(env, "K-dmg")[-1][0] == "auto_approve"


async def test_default_configuration_with_two_photos_still_needs_a_token(tmp_path: Path) -> None:
    # item I: the allowlist is empty by default, so evidence alone never moves money
    env = WriteEnv(tmp_path, evidence=_fake({(TICKET, BUYER): 2}))
    error = await env.err("issue_credit_note", await _damage_credit(env))
    assert error["type"] == "Unauthorized"
    assert await env.credit_notes() == []
    assert await env.idem("K-dmg") is None


async def test_the_default_reader_counts_zero_and_the_claims_uris_are_not_photos(
    tmp_path: Path,
) -> None:
    env = WriteEnv(tmp_path, auto_execute=ALLOW)  # no reader given: Deps default
    claim = await env.open_claim("K-c", qty=12, claim_type="damage")  # has evidence_uris
    error = await env.err(
        "issue_credit_note", await env.credit_args("K-dmg", eur("96.00"), claim_id=claim)
    )
    assert error["details"]["decision"] == "needs_info"
    assert NEEDS_PHOTOS in error["details"]["rule_ids"]


async def test_shortage_claims_need_no_photos_whatever_the_reader_says(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path, auto_execute=ALLOW, evidence=_fake({}))
    claim = await env.open_claim("K-s", qty=12, claim_type="shortage")
    await env.ok("issue_credit_note", await env.credit_args("K-s-cn", eur("96.00"), claim_id=claim))


async def test_photos_of_another_ticket_or_buyer_do_not_count(tmp_path: Path) -> None:
    counts = {("another-ticket", BUYER): 3, (TICKET, "B-99999"): 3}
    env = WriteEnv(tmp_path, auto_execute=ALLOW, evidence=_fake(counts))
    error = await env.err("issue_credit_note", await _damage_credit(env))
    assert NEEDS_PHOTOS in error["details"]["rule_ids"]


# --- the reader is asked with _meta only ---------------------------------------------------------
async def test_the_reader_gets_exactly_the_meta_ticket_and_acting_buyer(tmp_path: Path) -> None:
    reader = RecordingReader(2)
    env = WriteEnv(tmp_path, auto_execute=ALLOW, evidence=reader)
    ticket = "6f1c1c9e-5f43-4c52-9a43-0d6a8f1d2b11"
    args = await _damage_credit(env)
    await env.ok("issue_credit_note", args, ticket=ticket)
    assert reader.calls and set(reader.calls) == {(ticket, BUYER)}


@pytest.mark.parametrize("name", sorted(EVIDENCE_NAMES | {"ticket_id", "acting_buyer_id"}))
async def test_a_call_cannot_carry_the_evidence_or_its_keys(tmp_path: Path, name: str) -> None:
    reader = RecordingReader(0)
    env = WriteEnv(tmp_path, auto_execute=ALLOW, evidence=reader)
    value: Any = 5 if "count" in name or name == "evidence" else "x"
    args = {**await _damage_credit(env), name: value}
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "ValidationError"
    assert reader.calls == []
    assert await env.credit_notes() == []


async def test_no_write_tool_schema_has_an_evidence_property(tmp_path: Path) -> None:
    tools = await WriteEnv(tmp_path).list_tools()
    for name in ("issue_credit_note", "issue_refund", "create_claim", "cancel_order"):
        props = set(tools[name].input_schema.get("properties", {}))
        assert not (props & EVIDENCE_NAMES), (name, props & EVIDENCE_NAMES)
    # the only evidence-like input is the list of URIs of create_claim, which is never counted
    assert "evidence_uris" in tools["create_claim"].input_schema["properties"]


# --- fail closed ----------------------------------------------------------------------------------
@pytest.mark.parametrize("sender", [None, False], ids=["missing", "false"])
async def test_an_unverified_sender_is_escalated_before_any_evidence_read(
    tmp_path: Path, sender: bool | None
) -> None:
    reader = RecordingReader(5)
    env = WriteEnv(tmp_path, auto_execute=ALLOW, evidence=reader)
    error = await env.err("issue_credit_note", await _damage_credit(env), sender_verified=sender)
    assert error["details"]["decision"] == "escalate"
    assert "CLM-SENDER-VERIFIED" in error["details"]["rule_ids"]
    assert reader.calls == []
    assert await env.credit_notes() == []


async def test_without_an_acting_buyer_the_tool_refuses_before_any_evidence_read(
    tmp_path: Path,
) -> None:
    reader = RecordingReader(5)
    env = WriteEnv(tmp_path, auto_execute=ALLOW, evidence=reader)
    error = await env.err("issue_credit_note", await _damage_credit(env), buyer=None)
    assert error["type"] == "Unauthorized"
    assert reader.calls == []


async def test_a_missing_ticket_in_meta_refuses_before_any_evidence_read(tmp_path: Path) -> None:
    reader = RecordingReader(5)
    env = WriteEnv(tmp_path, auto_execute=ALLOW, evidence=reader)
    error = await env.err("issue_credit_note", await _damage_credit(env), ticket=None)
    assert error["type"] == "Unauthorized"
    assert reader.calls == []


@pytest.mark.parametrize(
    "error", [RuntimeError("db down"), TimeoutError(), ConnectionError("reset")], ids=str
)
async def test_a_reader_that_raises_counts_as_zero(tmp_path: Path, error: Exception) -> None:
    reader = RecordingReader(error=error)
    env = WriteEnv(tmp_path, auto_execute=ALLOW, evidence=reader)
    got = await env.err("issue_credit_note", await _damage_credit(env))
    assert got["type"] == "PolicyRejected"  # not an internal error, and never a payout
    assert got["details"]["decision"] == "needs_info"
    assert NEEDS_PHOTOS in got["details"]["rule_ids"]
    assert reader.calls
    assert await env.credit_notes() == []


@pytest.mark.parametrize("bad", [-1, None, "2", 2.5], ids=repr)
async def test_a_nonsense_count_never_auto_approves(tmp_path: Path, bad: Any) -> None:
    class Odd:
        async def count(self, *, ticket_id: str, acting_buyer_id: str) -> Any:
            return bad

    env = WriteEnv(tmp_path, auto_execute=ALLOW, evidence=Odd())
    got = await env.err("issue_credit_note", await _damage_credit(env))
    assert got["type"] in {"PolicyRejected", "ValidationError"}
    assert await env.credit_notes() == []


async def test_the_overpayment_path_never_reads_evidence(tmp_path: Path) -> None:
    reader = RecordingReader(5)
    env = WriteEnv(tmp_path, auto_execute=ALLOW, evidence=reader)
    args = await env.refund_args("K-op", eur("10.00"), so_no=SO)  # no claim: overpayment
    await env.err("issue_refund", args)  # nothing is overpaid on the seeded order
    assert reader.calls == []
