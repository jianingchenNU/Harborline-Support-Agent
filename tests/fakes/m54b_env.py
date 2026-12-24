# ruff: noqa: S608
"""Environment of the M5.4b tests: the real FastAPI app in-process on the dev Postgres as
`app_api` (what compose `api` runs as, owner ruling R6), a recording resume enqueuer, a signing
key generated in the test, and builders for the rows the worker's `request_approval` would write.

Rows are committed by the owner `app` under unique ids (the API must see them; its writes
commit). `ticket_events` and `approval_decisions` are append-only, so a test run leaves rows in
the dev database, as the M5.4a tests do (`fakes.m54a_pg`); `Env.close()` keeps the queue clean:
every request still `awaiting_approval` is rejected by the owner, minted token rows are deleted
and the users created are deactivated.

Interfaces these tests FIX for the implementer (m5b-plan leaves them open):
- `api.app.create_app(settings, ..., enqueuer=...)`: the signing key is read from
  `settings.approval_signing_key_file` (plan §3.5); the enqueuer has
  `async enqueue_resume(approval_id: UUID) -> None` besides `enqueue_inbound`; `ArqEnqueuer`
  implements it with `enqueue_job("resume_approval", str(approval_id),
  _job_id=f"resume:{approval_id}")`.
- `policy_facts[i]` of a request row is the JSON of the typed facts of the i-th action
  (`ClaimsRefundsFacts.model_dump(mode="json")`) and `{}` for an action without a policy; the
  policy id and version come from `verdicts[i]` (`PolicyVerdict` JSON, `null` without a policy).
  Index `i` = position in `actions` = `sop_ordinal` in these fixtures.
- `api.approvals.minting.sign_claims(key, claims, *, kid) -> str` is the one function that turns
  claims into the compact JWT (the hook of T-SEC-7(e)); `MintFailed` lives in the same module.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from common.config import Settings
from common.money import Money
from fakes import m54a_pg as pg
from fakes.console_contract import check_response
from fakes.intake_env import build_app, make_settings, new_store
from policy import evaluate
from policy.actions import TIERS, payload_hash
from policy.facts import ClaimsRefundsFacts

REPO = Path(__file__).resolve().parents[2]
BUYER = "B-10421"
SO_NO = "SO-2026-01842"
POLICY_ID = "claims_refunds"
APPROVER_KEYS = ("supervisor", "finance")
FLAGGED = ("sanctions_hit", "bec_suspected", "escalation_signal")


def eur(amount: str | int) -> Money:
    if isinstance(amount, int):
        return Money(amount_minor=amount, currency="EUR")
    whole, _, frac = amount.replace(",", "").partition(".")
    return Money(amount_minor=int(whole) * 100 + int((frac + "00")[:2]), currency="EUR")


def usd(amount: str | int) -> Money:
    return Money(amount_minor=eur(amount).amount_minor, currency="USD")


def money_json(m: Money) -> dict[str, Any]:
    return {"amount_minor": m.amount_minor, "currency": m.currency}


# --- the test signing key (scripts/approval_keys.py writes both files, as in dev) ---------------
def _load_keys_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "approval_keys_for_m54b", REPO / "scripts" / "approval_keys.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@dataclass(frozen=True)
class SigningKeys:
    """A fresh Ed25519 pair in `directory`: the PEM the API loads and the JWKS commerce-mcp
    loads (no key file of the repository is read)."""

    pem: Path
    jwks: Path
    kid: str

    @classmethod
    def generate(cls, directory: Path) -> SigningKeys:
        script = _load_keys_script()
        script.ensure(directory)
        jwks = directory / script.VERIFY_KEYS_FILE
        (key,) = json.loads(jwks.read_text())["keys"]
        return cls(directory / script.SIGNING_KEY_FILE, jwks, key["kid"])

    def keyset(self) -> Any:
        from commerce_mcp.tokens import KeySet

        return KeySet.from_jwks_file(self.jwks)


# --- recording enqueuer ----------------------------------------------------------------------
class ResumeRecorder:
    """JobEnqueuer fake: the first `fail_times` resume attempts raise (queue unreachable)."""

    def __init__(self, fail_times: int = 0) -> None:
        self.fail_times = fail_times
        self.resume_attempts: list[uuid.UUID] = []
        self.resumes: list[uuid.UUID] = []
        self.inbound: list[uuid.UUID] = []
        self.release_fail_times = 0
        self.release_attempts: list[uuid.UUID] = []
        self.releases: list[uuid.UUID] = []
        self.suggestions: list[uuid.UUID] = []
        self.sender_check: Any = None

    async def enqueue_release(self, draft_id: uuid.UUID) -> None:
        """M7.B6: the job `release_reply` of a released draft."""
        self.release_attempts.append(draft_id)
        if self.release_fail_times > 0:
            self.release_fail_times -= 1
            raise ConnectionError("valkey unavailable")
        self.releases.append(draft_id)

    async def enqueue_suggestion(self, request_id: uuid.UUID) -> None:
        """M8.0b: the job `write_draft_suggestion` of a requested draft."""
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ConnectionError("valkey unavailable")
        self.suggestions.append(request_id)

    async def check_sender(self, message_id: uuid.UUID, user_id: uuid.UUID) -> list[str] | None:
        """M8.9: `sender_check` is the worker; without one there is no answer."""
        if self.sender_check is None:
            return None
        return await self.sender_check(message_id, user_id)

    async def enqueue_inbound(self, message_id: uuid.UUID) -> None:
        self.inbound.append(message_id)

    async def enqueue_resume(self, approval_id: uuid.UUID) -> None:
        self.resume_attempts.append(approval_id)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ConnectionError("valkey unavailable")
        self.resumes.append(approval_id)


# --- row builders ---------------------------------------------------------------------------
def claim_facts(
    requested: Money,
    *,
    claim_type: str = "damage",
    affected: Money | None = None,
    flags: tuple[str, ...] = (),
    fx: str = "1.08",
    delivered: date | None = date(2026, 12, 5),
    reported: date = date(2026, 12, 8),
    photos: int = 2,
    paid: Money | None = None,
) -> ClaimsRefundsFacts:
    cur = requested.currency
    return ClaimsRefundsFacts(
        order_status="DELIVERED",
        buyer_flags=list(flags),
        sender_verified=True,
        fx_to_usd=Decimal(fx),
        claim_type=claim_type,
        delivered_at=None if claim_type == "overpayment" else delivered,
        reported_at=reported,
        evidence_photos_count=photos,
        requested_amount=requested,
        affected_lines_value=affected or requested,
        paid_amount=paid or Money(amount_minor=1_840_000, currency=cur),
        already_refunded_or_credited=Money.zero(cur),
        auto_approved_last_30d=Money.zero(cur),
    )


def action(
    action_type: str,
    payload: Mapping[str, Any],
    *,
    index: int,
    so_no: str | None = SO_NO,
    version: str | None = "7",
    approval_version: str | None = None,
    buyer: str = BUYER,
) -> dict[str, Any]:
    """A ProposedAction as JSON (contracts/agent-state.md)."""
    return {
        "action_type": action_type,
        "tier": TIERS[action_type],
        "so_no": so_no,
        "sop_ordinal": index,
        "payload": dict(payload),
        "expected_version": version,
        "approval_version": approval_version if approval_version is not None else version,
        "payload_hash": payload_hash(action_type, buyer, payload),
        "idempotency_key": f"k-{uuid.uuid4().hex}",
        "rationale": f"m54b {action_type}",
    }


def credit_note(amount: Money, *, index: int = 0, **kw: Any) -> dict[str, Any]:
    return action(
        "issue_credit_note",
        {
            "so_no": SO_NO,
            "amount": money_json(amount),
            "reason_code": "claim_damage",
            "claim_id": "CLM-1",
        },
        index=index,
        **kw,
    )


def refund(amount: Money, *, index: int = 0, **kw: Any) -> dict[str, Any]:
    return action(
        "issue_refund",
        {
            "so_no": SO_NO,
            "amount": money_json(amount),
            "reason_code": "overpayment",
            "claim_id": None,
            "method": "original_method",
        },
        index=index,
        **kw,
    )


def create_claim(*, index: int = 0) -> dict[str, Any]:
    return action(
        "create_claim",
        {
            "so_no": SO_NO,
            "type": "damage",
            "lines": [{"sku": "37446", "qty": 12}],
            "description": "",
            "evidence_uris": [],
        },
        index=index,
        version=None,
    )


def update_contact(*, index: int = 0) -> dict[str, Any]:
    return action(
        "update_contact",
        {"contact_id": "C-77", "fields": {"phone": "+49 40 123456"}},
        index=index,
        so_no=None,
        version=None,
        approval_version="c:0123456789abcdef",
    )


@dataclass
class Spec:
    """What `request_approval` stores for a round: actions, verdicts, facts, approvers."""

    actions: list[dict[str, Any]]
    verdicts: list[dict[str, Any] | None]
    facts: list[dict[str, Any]]
    approvers: list[str]
    tier: str

    @classmethod
    def money(
        cls,
        facts: ClaimsRefundsFacts,
        *,
        tool: str = "issue_credit_note",
        extra_first: list[dict[str, Any]] | None = None,
        approvers: list[str] | None = None,
    ) -> Spec:
        verdict = evaluate(POLICY_ID, facts)
        builder = credit_note if tool == "issue_credit_note" else refund
        pre = extra_first or []
        idx = len(pre)
        acts = [*pre, builder(facts.requested_amount, index=idx)]
        verdicts: list[dict[str, Any] | None] = [None] * idx + [verdict.model_dump(mode="json")]
        pfacts: list[dict[str, Any]] = [{}] * idx + [facts.model_dump(mode="json")]
        required = approvers or (
            sorted(set(verdict.approvers) & set(APPROVER_KEYS)) or ["supervisor"]
        )
        return cls(acts, verdicts, pfacts, required, "R3")

    @classmethod
    def credit_note_1150(cls) -> Spec:
        return cls.money(claim_facts(eur("1150.00")))

    @classmethod
    def refund_2400(cls) -> Spec:
        """06 "Large refunds need two keys": EUR 2,400.00 overpayment at 1 EUR = 1.08 USD."""
        facts = claim_facts(eur("2400.00"), claim_type="overpayment")
        return cls.money(facts, tool="issue_refund")

    @classmethod
    def policyless_contact(cls) -> Spec:
        return cls([update_contact()], [None], [{}], ["supervisor"], "R2")


@dataclass
class User:
    id: uuid.UUID
    token: str = field(repr=False)  # a bearer token: never in an assertion message
    pat_id: uuid.UUID
    roles: list[str]

    @property
    def actor(self) -> str:
        return f"user:{self.id}"


@dataclass
class Req:
    id: uuid.UUID
    ticket_id: uuid.UUID
    message_id: uuid.UUID
    spec: Spec
    round: int = 0


class Env:
    def __init__(
        self,
        keys: SigningKeys,
        *,
        enqueuer: Any = None,
        settings: Settings | None = None,
        clock: Callable[[], datetime] | None = None,
        reply_guard: Any = None,
    ) -> None:
        self.keys = keys
        self.api: AsyncEngine = pg.api_engine()
        self.owner: AsyncEngine = pg.owner_engine()
        self.enqueuer = enqueuer if enqueuer is not None else ResumeRecorder()
        self.settings = settings or make_settings(approval_signing_key_file=keys.pem)
        self.store: Any = new_store()  # M7b.1: the photos the API serves
        self.app: Any = build_app(
            self.settings,
            store=self.store,
            session_factory=async_sessionmaker(self.api, expire_on_commit=False),
            enqueuer=self.enqueuer,
            clock=clock or (lambda: datetime.now(UTC)),
            reply_guard=reply_guard,
        )
        self.users: list[User] = []
        self.requests: list[Req] = []
        self.tickets: list[uuid.UUID] = []

    # --- arrangement (owner) -----------------------------------------------------------------
    async def user(self, roles: list[str], *, active: bool = True) -> User:
        async with self.owner.begin() as c:
            uid = await pg.add_user(c, roles, active=active)
            pat_id, token = await pg.add_pat(c, uid)
        u = User(uid, token, pat_id, roles)
        self.users.append(u)
        return u

    async def ticket(
        self,
        *,
        status: str = "awaiting_approval",
        flags: list[str] | None = None,
        assignee: str | None = None,
    ) -> uuid.UUID:
        tid = uuid.uuid4()
        async with self.owner.begin() as c:
            await c.execute(
                text(
                    "INSERT INTO app.tickets (id, status, buyer_id, flags, assignee_id)"
                    " VALUES (:id, :s, :b, CAST(:f AS jsonb), :a)"
                ),
                {"id": tid, "s": status, "b": BUYER, "f": json.dumps(flags or []), "a": assignee},
            )
        self.tickets.append(tid)
        return tid

    async def message(self, ticket_id: uuid.UUID) -> uuid.UUID:
        mid = uuid.uuid4()
        async with self.owner.begin() as c:
            await c.execute(
                text(
                    "INSERT INTO app.messages (id, ticket_id, direction, message_id, from_addr,"
                    " received_at) VALUES (:m, :t, 'inbound', :mid, 'x@m54b.example', now())"
                ),
                {"m": mid, "t": ticket_id, "mid": f"<{mid}@m54b.example>"},
            )
        return mid

    async def request(
        self,
        spec: Spec | None = None,
        *,
        ticket_id: uuid.UUID | None = None,
        ticket_status: str = "awaiting_approval",
        flags: list[str] | None = None,
        assignee: str | None = None,
        round_: int = 0,
        message_id: uuid.UUID | None = None,
    ) -> Req:
        spec = spec or Spec.credit_note_1150()
        tid = ticket_id or await self.ticket(status=ticket_status, flags=flags, assignee=assignee)
        mid = message_id or await self.message(tid)
        params = pg.request_params(
            tid,
            mid,
            round=round_,
            buyer_id=BUYER,
            actions=json.dumps(spec.actions),
            verdicts=json.dumps(spec.verdicts),
            policy_facts=json.dumps(spec.facts),
            approvers_required=spec.approvers,
            tier=spec.tier,
            assigned_to=f"pool:{spec.approvers[0]}",
        )
        async with self.owner.begin() as c:
            await c.execute(text(pg.INSERT_REQUEST), params)
        req = Req(params["id"], tid, mid, spec, round_)
        self.requests.append(req)
        return req

    async def set_ticket(self, ticket_id: uuid.UUID, **columns: Any) -> None:
        sets = ", ".join(
            f"{k} = CAST(:{k} AS jsonb)" if k == "flags" else f"{k} = :{k}" for k in columns
        )
        values = {k: json.dumps(v) if k == "flags" else v for k, v in columns.items()}
        async with self.owner.begin() as c:
            await c.execute(
                text(f"UPDATE app.tickets SET {sets} WHERE id = :id"), {"id": ticket_id, **values}
            )

    async def owner_sql(self, sql: str, **params: Any) -> None:
        async with self.owner.begin() as c:
            await c.execute(text(sql), params)

    # --- HTTP ----------------------------------------------------------------------------------
    async def call(
        self,
        who: User | str | None,
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
        *,
        content: bytes | None = None,
    ) -> httpx.Response:
        headers: dict[str, str] = {}
        if who is not None:
            token = who.token if isinstance(who, User) else who
            headers["Authorization"] = f"Bearer {token}"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, raise_app_exceptions=False),
            base_url="http://t",
        ) as client:
            if content is not None:
                headers["Content-Type"] = "application/json"
                resp = await client.request(method, path, headers=headers, content=content)
            else:
                resp = await client.request(method, path, headers=headers, json=body)
        check_response(method, path, resp)  # M7.B2: every answer fits the console contract
        return resp

    async def decide(
        self,
        who: User | str | None,
        approval_id: uuid.UUID,
        decision: str = "approve",
        *,
        revision: int = 1,
        **extra: Any,
    ) -> httpx.Response:
        body = {"decision": decision, "revision": revision, **extra}
        return await self.call(who, "POST", f"/v1/approvals/{approval_id}/decision", body)

    async def edit(
        self,
        who: User,
        req: Req,
        amount: Money,
        *,
        revision: int = 1,
        action_index: int | None = None,
        **extra: Any,
    ) -> httpx.Response:
        index = len(req.spec.actions) - 1 if action_index is None else action_index
        return await self.decide(
            who,
            req.id,
            "edit",
            revision=revision,
            edited_action={"action_index": index, "amount": money_json(amount)},
            **extra,
        )

    async def takeover(self, who: User | str | None, ticket_id: uuid.UUID) -> httpx.Response:
        return await self.call(who, "POST", f"/v1/tickets/{ticket_id}/takeover", {})

    # --- reads (owner) -------------------------------------------------------------------------
    async def row(self, approval_id: uuid.UUID) -> dict[str, Any]:
        async with self.owner.connect() as c:
            r = (
                (
                    await c.execute(
                        text("SELECT * FROM app.approval_requests WHERE id = :i"),
                        {"i": approval_id},
                    )
                )
                .mappings()
                .one()
            )
        return dict(r)

    async def decisions(self, approval_id: uuid.UUID) -> list[dict[str, Any]]:
        async with self.owner.connect() as c:
            rows = (
                (
                    await c.execute(
                        text(
                            "SELECT * FROM app.approval_decisions"
                            " WHERE approval_id = :i ORDER BY at"
                        ),
                        {"i": approval_id},
                    )
                )
                .mappings()
                .all()
            )
        return [dict(r) for r in rows]

    async def tokens(self, approval_id: uuid.UUID) -> list[dict[str, Any]]:
        """Minted token rows, read as the owner (the API itself cannot read the column)."""
        async with self.owner.connect() as c:
            rows = (
                (
                    await c.execute(
                        text(
                            "SELECT * FROM app.approval_tokens WHERE approval_id = :i"
                            " ORDER BY action_index"
                        ),
                        {"i": approval_id},
                    )
                )
                .mappings()
                .all()
            )
        return [dict(r) for r in rows]

    async def events(self, ticket_id: uuid.UUID, type_: str | None = None) -> list[dict[str, Any]]:
        sql = (
            "SELECT type, actor, payload, policy_version FROM app.ticket_events"
            " WHERE ticket_id = :t"
        )
        params: dict[str, Any] = {"t": ticket_id}
        if type_ is not None:
            sql += " AND type = :ty"
            params["ty"] = type_
        async with self.owner.connect() as c:
            rows = (await c.execute(text(sql + " ORDER BY id"), params)).mappings().all()
        return [dict(r) for r in rows]

    async def ticket_row(self, ticket_id: uuid.UUID) -> dict[str, Any]:
        async with self.owner.connect() as c:
            r = (
                (await c.execute(text("SELECT * FROM app.tickets WHERE id = :t"), {"t": ticket_id}))
                .mappings()
                .one()
            )
        return dict(r)

    async def takeovers(self, ticket_id: uuid.UUID) -> list[uuid.UUID]:
        async with self.owner.connect() as c:
            rows = await c.execute(
                text("SELECT user_id FROM app.ticket_takeovers WHERE ticket_id = :t ORDER BY at"),
                {"t": ticket_id},
            )
            return [r.user_id for r in rows]

    # --- teardown -------------------------------------------------------------------------------
    async def close(self) -> None:
        async with self.owner.begin() as c:
            for r in self.requests:
                await c.execute(
                    text("DELETE FROM app.approval_tokens WHERE approval_id = :i"), {"i": r.id}
                )
                await c.execute(
                    text(
                        "UPDATE app.approval_requests SET status = 'rejected', decided_at = now()"
                        " WHERE id = :i AND status = 'awaiting_approval'"
                    ),
                    {"i": r.id},
                )
            for u in self.users:
                await c.execute(
                    text("UPDATE app.users SET active = false WHERE id = :u"), {"u": u.id}
                )
        await self.api.dispose()
        await self.owner.dispose()


def run_sync(coro_factory: Callable[[], Any]) -> Any:
    """Run an async scenario on a fresh loop (Hypothesis bodies, pytest-bdd steps)."""
    return asyncio.run(coro_factory())


def items_of(body: Any) -> list[dict[str, Any]]:
    """The list of a queue response, as a bare array or as `{"items": [...]}` (the plan fixes
    neither; reported as an ambiguity)."""
    return body["items"] if isinstance(body, dict) else body


__all__ = [
    "BUYER",
    "FLAGGED",
    "SO_NO",
    "Env",
    "Req",
    "ResumeRecorder",
    "SigningKeys",
    "Spec",
    "User",
    "claim_facts",
    "credit_note",
    "eur",
    "items_of",
    "money_json",
    "refund",
    "run_sync",
    "usd",
]
