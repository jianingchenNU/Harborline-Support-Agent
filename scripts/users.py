"""Operator CLI for approver users and personal access tokens (M5.4a; m5b-plan §2.2).

    uv run --frozen python scripts/users.py create --email E --name N --roles r1,r2
    uv run --frozen python scripts/users.py issue-token --email E --label L [--days N]   # N ≤ 30
    uv run --frozen python scripts/users.py list-tokens --email E
    uv run --frozen python scripts/users.py revoke-token --id PAT_ID
    uv run --frozen python scripts/users.py deactivate --email E

Connects as the schema owner `app` through the host-side `DATABASE_URL` (environment or .env).
`issue-token` prints the token ONCE to stdout with `print` (never through a logger) and stores
only its SHA-256; nothing else it prints contains the token or the digest. Issuance and
revocation write `app.pat_audit` in the same transaction as the PAT row; `revoke-token` and
`deactivate` also end the open console sessions concerned there (M7.B4). Every command prints
one audit line to stdout; failures go to stderr with a non-zero exit code. Roles are read from
`app.users` on every API request, so `create` with other roles needs no new token.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import re
import secrets
import sys
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from common.approvals.models import UserSession
from common.config import get_settings
from common.db import create_engine

ROLES = ("specialist", "supervisor", "finance", "compliance", "admin")
MAX_DAYS = 30
EMAIL = re.compile(r"[!-~]+@[!-~]+")
ACTOR = "cli"


class CliError(Exception):
    """A refusal with a message for stderr (never contains a token)."""


def _email(value: str) -> str:
    if not EMAIL.fullmatch(value) or value != value.lower():
        raise CliError("email must be lower-case ASCII (user@domain)")
    return value


async def _user_id(conn: AsyncConnection, email: str) -> tuple[uuid.UUID, bool]:
    row = (
        await conn.execute(
            text("SELECT id, active FROM app.users WHERE email = :e"), {"e": _email(email)}
        )
    ).one_or_none()
    if row is None:
        raise CliError(f"no user with email {email}")
    return row.id, row.active


async def create(conn: AsyncConnection, args: argparse.Namespace) -> list[str]:
    roles = sorted({r.strip() for r in str(args.roles).split(",") if r.strip()})
    unknown = [r for r in roles if r not in ROLES]
    if not roles or unknown:
        raise CliError(f"roles must be a non-empty subset of {','.join(ROLES)}")
    email = _email(args.email)
    exists = (
        await conn.execute(text("SELECT 1 FROM app.users WHERE email = :e"), {"e": email})
    ).scalar()
    if exists:
        raise CliError(f"a user with email {email} exists")
    user_id = uuid.uuid4()
    await conn.execute(
        text("INSERT INTO app.users (id, email, name, roles) VALUES (:id, :e, :n, :r)"),
        {"id": user_id, "e": email, "n": args.name, "r": roles},
    )
    return [f"users: created user {user_id} email={email} roles={','.join(roles)}"]


async def issue_token(conn: AsyncConnection, args: argparse.Namespace) -> list[str]:
    days = int(args.days)
    if not 1 <= days <= MAX_DAYS:
        raise CliError(f"--days must be between 1 and {MAX_DAYS}")
    label = str(args.label)
    if len(label) > 100:
        raise CliError("--label must be at most 100 characters")
    user_id, active = await _user_id(conn, args.email)
    if not active:
        raise CliError(f"user {args.email} is deactivated")
    pat_id = uuid.uuid4()
    created = datetime.now(UTC)
    expires = created + timedelta(days=days)
    token = "hlpat_" + secrets.token_urlsafe(32)
    await conn.execute(
        text(
            "INSERT INTO app.personal_access_tokens (id, user_id, token_sha256, label, created_at,"
            " expires_at) VALUES (:id, :u, :d, :l, :c, :x)"
        ),
        {
            "id": pat_id,
            "u": user_id,
            "d": hashlib.sha256(token.encode("ascii")).hexdigest(),
            "l": label,
            "c": created,
            "x": expires,
        },
    )
    await conn.execute(
        text(
            "INSERT INTO app.pat_audit (pat_id, user_id, action, actor, at)"
            " VALUES (:p, :u, 'issued', :a, :at)"
        ),
        {"p": pat_id, "u": user_id, "a": ACTOR, "at": created},
    )
    return [
        f"users: issued token {pat_id} to {args.email}, expires {expires.isoformat()}",
        "Token (shown once, store it now):",
        token,
    ]


async def list_tokens(conn: AsyncConnection, args: argparse.Namespace) -> list[str]:
    user_id, _ = await _user_id(conn, args.email)
    rows = (
        await conn.execute(
            text(
                "SELECT id, label, created_at, expires_at, revoked_at"
                " FROM app.personal_access_tokens WHERE user_id = :u ORDER BY created_at"
            ),
            {"u": user_id},
        )
    ).all()
    lines = [f"users: {len(rows)} token(s) of {args.email}"]
    for r in rows:
        revoked = r.revoked_at.isoformat() if r.revoked_at else "-"
        lines.append(
            f"{r.id}\tlabel={r.label}\tcreated={r.created_at.isoformat()}"
            f"\texpires={r.expires_at.isoformat()}\trevoked={revoked}"
        )
    return lines


async def _end_sessions(
    conn: AsyncConnection, where: ColumnElement[bool], reason: str, now: datetime
) -> None:
    """End the open console sessions of a token or a user; an ended row is never touched."""
    statement = (
        update(UserSession)
        .where(where, UserSession.ended_at.is_(None))
        .values(ended_at=now, end_reason=reason)
    )
    await conn.execute(statement)


async def revoke_token(conn: AsyncConnection, args: argparse.Namespace) -> list[str]:
    try:
        pat_id = uuid.UUID(str(args.id))
    except ValueError:
        raise CliError("--id must be a token id (uuid)") from None
    now = datetime.now(UTC)
    row = (
        await conn.execute(
            text(
                "UPDATE app.personal_access_tokens SET revoked_at = :now"
                " WHERE id = :id AND revoked_at IS NULL RETURNING user_id"
            ),
            {"now": now, "id": pat_id},
        )
    ).one_or_none()
    if row is None:
        raise CliError(f"no unrevoked token with id {pat_id}")
    await conn.execute(
        text(
            "INSERT INTO app.pat_audit (pat_id, user_id, action, actor, at)"
            " VALUES (:p, :u, 'revoked', :a, :at)"
        ),
        {"p": pat_id, "u": row.user_id, "a": ACTOR, "at": now},
    )
    await _end_sessions(conn, UserSession.pat_id == pat_id, "token_revoked", now)
    return [f"users: revoked token {pat_id}"]


async def deactivate(conn: AsyncConnection, args: argparse.Namespace) -> list[str]:
    user_id, _ = await _user_id(conn, args.email)
    await conn.execute(text("UPDATE app.users SET active = false WHERE id = :u"), {"u": user_id})
    await _end_sessions(conn, UserSession.user_id == user_id, "user_inactive", datetime.now(UTC))
    return [f"users: deactivated user {user_id} email={args.email}"]


COMMANDS = {
    "create": create,
    "issue-token": issue_token,
    "list-tokens": list_tokens,
    "revoke-token": revoke_token,
    "deactivate": deactivate,
}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="users.py", description="Approver users and personal access tokens (M5.4a)."
    )
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("create")
    c.add_argument("--email", required=True)
    c.add_argument("--name", required=True)
    c.add_argument("--roles", required=True, help=f"comma-separated subset of {','.join(ROLES)}")
    i = sub.add_parser("issue-token")
    i.add_argument("--email", required=True)
    i.add_argument("--label", required=True)
    i.add_argument("--days", type=int, default=MAX_DAYS, help=f"1..{MAX_DAYS} (default)")
    lt = sub.add_parser("list-tokens")
    lt.add_argument("--email", required=True)
    r = sub.add_parser("revoke-token")
    r.add_argument("--id", required=True)
    d = sub.add_parser("deactivate")
    d.add_argument("--email", required=True)
    return p


async def run(args: argparse.Namespace) -> list[str]:
    """Run one command in one transaction; its output lines are printed only after commit."""
    engine = create_engine(get_settings().database_url.get_secret_value(), hide_parameters=True)
    try:
        async with engine.begin() as conn:
            return await COMMANDS[args.command](conn, args)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        lines = asyncio.run(run(args))
    except CliError as exc:
        print(f"users: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # database errors: the class only, never parameters or rows
        print(f"users: {args.command} failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    for line in lines:  # the token line of issue-token is printed here, once, with print
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
