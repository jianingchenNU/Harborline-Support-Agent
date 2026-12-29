"""Issue two role-specific broker tokens, inside the dedicated demo database only.

Only SHA-256 digests arrive on stdin. This tool never sees the unencoded tokens.
It has no public listener, user creation, permission grants or role changes.
"""

import asyncio
import os
import re
import sys
from urllib.parse import urlsplit

from common.clock import ENV_NAME as FIXED_CLOCK_ENV

ORIGIN = "https://demo.example"
MARKER = (
    "harborline-interactive-v1-16d71355a07c97409c973dc6a0d068d483c530aa19b8f59740a9b42988e12bf0"
)
LABEL = "interactive-gateway"
PEOPLE = {
    "sam": ("demo-sam@harborline.example", "Sam", "supervisor"),
    "fei": ("demo-fei@harborline.example", "Fei", "finance"),
}


class Refused(Exception):
    pass


def settings(env):
    try:
        url = urlsplit(env["DATABASE_URL"])
        accepted = (
            env.get("INTERACTIVE_AUTH") == "1"
            and env.get("CONSOLE_ORIGIN") == ORIGIN
            and env.get("PUBLIC_DEMO") == "false"
            and not env.get("HARBORLINE_PUBLIC_DEMO_STATE")
            and not env.get(FIXED_CLOCK_ENV)
            and re.fullmatch(r"-?[0-9]{1,10}", env["SERVICE_OFFSET"])
            and url.scheme == "postgresql+asyncpg"
            and url.username == "app"
            and bool(url.password)
            and url.hostname == "interactive-postgres"
            and url.port == 5432
            and url.path == "/harborline_demo"
            and not url.query
            and not url.fragment
        )
    except (KeyError, ValueError):
        accepted = False
    if not accepted:
        raise Refused("auth_environment")
    return url._replace(scheme="postgresql").geturl(), int(env["SERVICE_OFFSET"])


def digests(stream):
    lines = [stream.readline(67) for _ in PEOPLE]
    if (
        not all(re.fullmatch(rb"[0-9a-f]{64}\n", row) for row in lines)
        or len(set(lines)) != len(PEOPLE)
        or stream.readline(5) != b"end\n"
    ):
        raise Refused("auth_input")
    return {k: v[:64].decode("ascii") for k, v in zip(PEOPLE, lines, strict=True)}


async def revoke(db, token_id):
    await db.execute(
        """WITH retired AS (
             UPDATE app.personal_access_tokens SET revoked_at=now()
             WHERE id=$1 AND revoked_at IS NULL RETURNING id,user_id
           )
           INSERT INTO app.pat_audit (pat_id,user_id,action,actor,at)
           SELECT id,user_id,'revoked','cli',now() FROM retired""",
        token_id,
    )
    await db.execute(
        """UPDATE app.user_sessions SET ended_at=now(),end_reason='token_revoked'
           WHERE pat_id=$1 AND ended_at IS NULL""",
        token_id,
    )


async def reconcile(db, action, wanted, offset):
    if not await db.fetchval(
        """SELECT current_database()='harborline_demo' AND current_user='app'
                  AND shobj_description(oid,'pg_database')=$1
           FROM pg_database WHERE datname=current_database()""",
        MARKER,
    ):
        raise Refused("auth_database")
    if action != "status":
        await db.execute("SELECT pg_advisory_xact_lock(7711653292)")

    # The PAT middleware uses the running demo clock. Issue a 30-day credential
    # on that clock, independently of the real UTC accounting day.
    ids = {}
    for key, (email, name, role) in PEOPLE.items():
        row = await db.fetchrow("SELECT id,name,roles,active FROM app.users WHERE email=$1", email)
        if not row or row["name"] != name or row["roles"] != [role] or not row["active"]:
            raise Refused("auth_operator")
        ids[row["id"]] = key
    if len(ids) != 2:
        raise Refused("auth_operator")
    rows = await db.fetch(
        """SELECT id,user_id,label,
               expires_at > now() + make_interval(secs => $3::double precision) AS valid,
               token_sha256=$1::char(64) AS sam,token_sha256=$2::char(64) AS fei
           FROM app.personal_access_tokens WHERE revoked_at IS NULL""",
        wanted["sam"],
        wanted["fei"],
        float(offset),
    )
    keep, retire = set(), []
    for row in rows:
        person = ids.get(row["user_id"])
        if person is None or row["label"] not in (LABEL, "public-demo"):
            raise Refused("auth_unexpected_token")
        if row["label"] == LABEL:
            if row["valid"] and row[person] and person not in keep:
                keep.add(person)
                continue
            if row["valid"] or action == "status":
                raise Refused("auth_unexpected_token" if row["valid"] else "auth_rotate_required")
            if row[person]:
                raise Refused("auth_rotate_required")
        elif action == "status":
            raise Refused("auth_public_token")
        retire.append(row["id"])
    if action == "status":
        if keep != set(PEOPLE):
            raise Refused("auth_missing")
        return
    for token_id in retire:
        await revoke(db, token_id)
    for uid, person in ids.items():
        if person not in keep:
            await db.execute(
                """WITH service AS (
                     SELECT now()+make_interval(secs => $4::double precision) AS at
                   ), issued AS (
                     INSERT INTO app.personal_access_tokens
                       (user_id,token_sha256,label,created_at,expires_at)
                     SELECT $1,$2,$3,at,at + interval '30 days' FROM service
                     RETURNING id,user_id
                   )
                   INSERT INTO app.pat_audit (pat_id,user_id,action,actor,at)
                   SELECT id,user_id,'issued','cli',now() FROM issued""",
                uid,
                wanted[person],
                LABEL,
                float(offset),
            )


async def run(url, offset, action, wanted):
    import asyncpg

    db = await asyncpg.connect(
        url,
        timeout=8,
        command_timeout=12,
        server_settings={"timezone": "UTC", "application_name": "interactive-auth"},
    )
    try:
        async with db.transaction(readonly=action == "status"):
            await reconcile(db, action, wanted, offset)
    finally:
        await db.close(timeout=5)


def main(argv, stream, env):
    try:
        if len(argv) != 1 or argv[0] not in ("status", "provision"):
            raise Refused("auth_action")
        url, offset = settings(env)
        asyncio.run(run(url, offset, argv[0], digests(stream)))
    except Refused as exc:
        print("STOP=" + str(exc))
        return 1
    except Exception:
        print("STOP=auth_database")
        return 1
    print("AUTH=interactive-ready")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdin.buffer, os.environ))
