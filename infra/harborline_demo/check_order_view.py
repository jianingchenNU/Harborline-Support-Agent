"""Run a throwaway PostgreSQL 17 instance with a UNIX socket only, exercising the listener query."""

# Static SQL fixtures and grouped assertions. No user input or external DSNs.
# ruff: noqa: E501, S101, S608, PT018
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
IMAGE = "pgvector/pgvector:1.0.0-pg17"
PG = """set -eu
export PGDATA=/tmp/pgdata PGHOST=/tmp PGUSER=postgres
initdb -A trust --encoding=UTF8 --no-locale --no-sync >/dev/null
pg_ctl -s -w -o "-F -k /tmp -c listen_addresses='' -c max_connections=10 -c shared_buffers=12MB" -l /tmp/server.log start
createdb harborline_demo
psql -U postgres -qAXt -v ON_ERROR_STOP=1 -d harborline_demo
pg_ctl -s -w -m fast stop
"""


def run_db(sql):
    commands = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "-i",
        "--network",
        "none",
        "--cap-drop",
        "ALL",
        "--read-only",
        "--user",
        "postgres",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,size=192m,mode=1777",  # noqa: S108 - ephemeral container
        "--tmpfs",
        "/var/lib/postgresql/data:rw,nosuid,nodev,size=12m,mode=1777",
        "--entrypoint",
        "timeout",
        IMAGE,
        "60",
        "bash",
        "-c",
        PG,
    ]
    result = subprocess.run(  # noqa: S603 - fixed container invocation
        commands, input=sql, capture_output=True, timeout=90, encoding="utf-8", errors="replace"
    )
    if result.returncode != 0:
        raise AssertionError(f"psql failed: {result.stderr[:1500]}\n{result.stdout[-550:]}")
    return result.stdout.splitlines()


def q(s):
    return "'" + s.replace("'", "''") + "'"


def lit(obj):
    return q(json.dumps(obj, separators=(",", ":"))) + "::jsonb"


PRELUDE = (ROOT / "order_view_fixture.sql").read_text(encoding="utf-8")
VIEW = "app.demo_mail_order_v4"
PRIVS = """
SET ROLE app_listener;
DO $check$
BEGIN
  IF has_column_privilege(current_user,'app.reply_drafts','facts','SELECT')
     OR has_table_privilege(current_user,'app.reply_drafts','SELECT')
     OR NOT has_column_privilege(current_user,'app.reply_drafts','body_text','SELECT')
     THEN RAISE EXCEPTION 'unexpected access to raw draft facts'; END IF;
  BEGIN
    PERFORM facts FROM app.reply_drafts;
    RAISE EXCEPTION 'query for facts succeeded as listener';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END;
$check$;
RESET ROLE;
"""
EVENTS = [
    dict(code="DEPA", classifier="ACT", location="CNNGB", at="2026-11-13T15:00:00Z"),
    dict(code="ARRI", classifier="PLN", location="GBFXT", at="2026-12-15T15:00:00Z"),
]
ORDER = dict(
    po_no="RO-1013",
    so_no="SO-2026-15047",
    status="SHIPPED",
    version="NOT-PUBLIC",
    milestones=EVENTS,
    consignee="NOT-PUBLIC",
    lines=[dict(desc="NOT-PUBLIC")],
)
TRACK = dict(
    status="SHIPPED",
    pol="CNNGB",
    pod="GBFXT",
    eta="2026-12-15",
    mode="SEA",
    carrier="NOT-PUBLIC",
    bl_no="NOT-PUBLIC",
    events=[
        dict(
            eventType="TRANSPORT",
            eventCode=e["code"],
            at=e["at"],
            classifier=e["classifier"],
            location=e["location"],
        )
        for e in EVENTS
    ],
)


def fact(index, content):
    return {"id": f"tool:s0-c{index}", "content": content}


GOOD = [fact(0, ORDER), fact(1, TRACK)]
FISHER = "kayleigh.smith@fisher-llc.example"
FISHER_EVENTS = [
    EVENTS[0],
    {**EVENTS[1], "classifier": "ACT"},
    dict(code="GTOT", classifier="ACT", location="GBFXT", at="2026-12-18T15:00:00Z"),
]
FISHER_ORDER = {
    **ORDER,
    "po_no": "FI-1007",
    "so_no": "SO-2026-14903",
    "milestones": FISHER_EVENTS,
    "status": "DELIVERED",
}
FISHER_TRACK = {
    **TRACK,
    "status": "DELIVERED",
    "events": [
        dict(
            eventType="EQUIPMENT" if e["code"] == "GTOT" else "TRANSPORT",
            eventCode=e["code"],
            classifier=e["classifier"],
            at=e["at"],
            location=e["location"],
        )
        for e in FISHER_EVENTS
    ],
}
FISHER_MUTATION = f"""
UPDATE app.messages SET buyer_id='B-17873',from_addr='{FISHER}',body_text='Has PO FI-1007 been delivered?',
       subject='Live email demo | FI-1007 | aaaaaaaa' WHERE direction='inbound';
UPDATE app.tickets SET buyer_id='B-17873';
UPDATE app.outbound_messages SET to_addr='{FISHER}';
UPDATE app.messages SET to_addrs='["{FISHER}"]' WHERE direction='outbound';
"""
CLAIM = (
    FISHER_MUTATION
    + """
UPDATE app.messages SET classification=jsonb_set(classification,'{primary,intent}','"damage_claim"'),
       body_text='The carton for FI-1007 arrived damaged.' WHERE direction='inbound';
UPDATE app.tickets SET status='awaiting_customer',status_reason='needs_info';
UPDATE app.reply_drafts SET kind='clarifying_question';
"""
)
SETFACT = "UPDATE app.reply_drafts SET facts="
EXE = """EXECUTE delivery(
'00000000-0000-0000-0000-000000000001',100000,'00000000-0000-0000-0000-000000000002',
'<live-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa@harborline.example>',
'B-12931','rita.porter@robinson-and-sons.example',
ARRAY['<live-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa@harborline.example>']);"""
FISHER_EXE = EXE.replace("B-12931", "B-17873").replace(
    "rita.porter@robinson-and-sons.example", FISHER
)
FOLLOWUP = (
    EXE.replace("000000000002", "000000000006")
    .replace("a" * 40, "b" * 40)
    .replace(
        "ARRAY[", "ARRAY['<live-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa@harborline.example>',"
    )
)
SECOND = """
INSERT INTO app.messages (id,ticket_id,message_id,in_reply_to,direction,from_addr,to_addrs,body_text,processed_at,sender_verified,buyer_id,subject,classification)
SELECT '00000000-0000-0000-0000-000000000006',ticket_id,'<live-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb@harborline.example>',message_id,direction,from_addr,to_addrs,
'Regarding PO RO-1013: When should I expect it?',now(),sender_verified,buyer_id,'Live email demo | RO-1013 | bbbbbbbb',classification
FROM app.messages WHERE direction='inbound';
INSERT INTO app.messages (id,ticket_id,message_id,in_reply_to,direction,from_addr,to_addrs,body_text,processed_at)
SELECT '00000000-0000-0000-0000-000000000007',ticket_id,'<reply2@harborline.example>','<live-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb@harborline.example>',direction,from_addr,to_addrs,'独立草稿',now()
FROM app.messages WHERE direction='outbound';
INSERT INTO app.reply_drafts (id,ticket_id,message_id,author,status,kind,body_text,facts)
SELECT '00000000-0000-0000-0000-000000000008',ticket_id,'00000000-0000-0000-0000-000000000006',author,status,kind,'独立草稿',null FROM app.reply_drafts;
INSERT INTO app.outbound_messages (id,ticket_id,message_id,draft_id,to_addr,status,kind)
SELECT '00000000-0000-0000-0000-000000000009',ticket_id,'00000000-0000-0000-0000-000000000006','00000000-0000-0000-0000-000000000008',to_addr,status,kind FROM app.outbound_messages;
"""


def main():
    from mail_service import QUERY, automatic
    from order_context import choose_shipping

    from guards.injection import detect_injection
    from guards.output import pii_findings

    if not __debug__:
        raise RuntimeError("Enable assertions for this contract test")
    backend = SimpleNamespace(
        linked=True, guards=SimpleNamespace(pii=pii_findings, injection=detect_injection)
    )
    view = (ROOT / "order_view.sql").read_text(encoding="utf-8").strip().rstrip(";") + ";"
    sql = [
        PRELUDE,
        PRIVS,
        "SET ROLE app;",
        view,
        f"GRANT SELECT ON {VIEW} TO app_listener;",
        "RESET ROLE;",
        PRIVS,
    ]
    query = QUERY.strip().rstrip(";")
    assert VIEW in query
    sql += [
        "SET ROLE app_listener;",
        f"PREPARE delivery AS SELECT to_jsonb(r) FROM ({query}) AS r;",
        "RESET ROLE;",
    ]
    tests = {}

    def add(name, facts=GOOD, mutation="", outcome="blocked", exe=EXE):
        sql.append("BEGIN;")
        sql.append(SETFACT + lit(facts) + ";")
        if mutation:
            sql.append(mutation + ";")
        sql.extend([f"SELECT {q(name)};", "SET LOCAL ROLE app_listener;", exe, "ROLLBACK;"])
        tests[name] = outcome

    add("linked-order", [fact(0, ORDER)], outcome="order")
    add("linked-tracking", outcome="tracking")
    add(
        "same-ticket-new-facts",
        facts=[],
        mutation=SECOND + SETFACT + lit(GOOD) + " WHERE id='00000000-0000-0000-0000-000000000008'",
        outcome="tracking",
        exe=FOLLOWUP,
    )
    add("same-ticket-missing-new-facts", mutation=SECOND, exe=FOLLOWUP)
    add(
        "same-ticket-different-po",
        mutation=SECOND
        + SETFACT
        + lit([fact(0, {**ORDER, "po_no": "FI-1007", "so_no": "SO-2026-14903"})])
        + " WHERE id='00000000-0000-0000-0000-000000000008'",
        outcome="hold",
        exe=FOLLOWUP,
    )
    add(
        "fisher-order-delivered",
        [fact(0, FISHER_ORDER), fact(1, FISHER_TRACK)],
        FISHER_MUTATION,
        "delivered",
        FISHER_EXE,
    )
    add(
        "fisher-claim-clarification",
        [fact(0, FISHER_ORDER), fact(1, FISHER_TRACK)],
        CLAIM,
        "claim",
        FISHER_EXE,
    )
    add(
        "fisher-claim-no-delivery",
        [fact(0, {**FISHER_ORDER, "milestones": EVENTS})],
        CLAIM,
        "hold",
        FISHER_EXE,
    )
    add(
        "fisher-claim-bad-so",
        [fact(0, {**FISHER_ORDER, "so_no": ORDER["so_no"]})],
        CLAIM,
        "hold",
        FISHER_EXE,
    )
    add("fisher-claim-wrong-ticket", GOOD, CLAIM, "hold", FISHER_EXE)
    add("wrong-buyer-correct-po", mutation=FISHER_MUTATION, outcome="hold", exe=FISHER_EXE)
    add("private-omitted", [*GOOD, dict(id="kb:xx", content="NOT-PUBLIC")], outcome="tracking")
    add(
        "wrong-draft-message",
        mutation="UPDATE app.reply_drafts SET message_id='00000000-0000-0000-0000-000000000003'",
    )
    add("wrong-current-message", exe=EXE.replace("000000000002", "000000000003"), outcome="absent")
    add("wrong-ticket-no", exe=EXE.replace("100000,", "100001,"), outcome="absent")
    add("wrong-mail-id", exe=EXE.replace("aaaaaaaa", "bbbbbbbb"), outcome="absent")
    add(
        "ignored-old-draft",
        facts=[],
        mutation="INSERT INTO app.reply_drafts(id,ticket_id,message_id,author,status,kind,body_text,facts,version) SELECT '00000000-0000-0000-0000-000000000008',ticket_id,message_id,'agent','superseded','reply',body_text,"
        + lit(GOOD)
        + ",2 FROM app.reply_drafts",
    )
    add("wrong-buyer", mutation="UPDATE app.tickets SET buyer_id='B-17873'")
    add("unverified", mutation="UPDATE app.messages SET sender_verified=false")
    add("unrelated-intent", mutation="UPDATE app.messages SET classification='{}'::jsonb")
    add("unprocessed", mutation="UPDATE app.messages SET processed_at=NULL")
    add("manual", mutation="UPDATE app.reply_drafts SET author='user:123'")
    add("not-ready", mutation="UPDATE app.reply_drafts SET status='superseded'")
    add("not-sent", mutation="UPDATE app.outbound_messages SET status='failed'")
    add("wrong-recipient", mutation="UPDATE app.outbound_messages SET to_addr='other@example.test'")
    add("guard-finding", mutation="UPDATE app.reply_drafts SET findings='[{}]'::jsonb")
    add("flagged", mutation="UPDATE app.tickets SET flags='[\"human_requested\"]'::jsonb")
    add("escalated", mutation="UPDATE app.tickets SET escalated_to='compliance'")
    add("wrong-ordinal", [dict(id="tool:s1-c0", content=ORDER)])
    add("extra-tool", [*GOOD, fact(2, TRACK)])
    add("duplicate-order", [*GOOD, fact(0, ORDER)])
    add("duplicate-tracking", [*GOOD, fact(1, TRACK)])
    add("no-order", [fact(1, TRACK)])
    add("malformed-object", dict(content=ORDER))
    add("malformed-scalar", True)
    add("null-facts", None)
    add("sql-null", mutation="UPDATE app.reply_drafts SET facts=NULL")
    add("null-element", [*GOOD, None])
    add("invalid-order-payload", [fact(0, [])])
    add("invalid-milestones", [fact(0, {**ORDER, "milestones": 42})])
    add("invalid-events", [fact(0, ORDER), fact(1, {**TRACK, "events": "bad"})])
    add("invalid-tracking", [fact(0, ORDER), fact(1, True)])
    for key, value in [
        ("po_no", "FI-1007"),
        ("so_no", "SO-2026-14903"),
        ("status", "ARRIVED"),
        ("status", "CANCELLED"),
        ("status", []),
        ("version", ""),
        ("po_no", {"value": "NOT-PUBLIC"}),
        ("milestones", []),
        ("milestones", [None]),
        ("milestones", [{**EVENTS[0], "at": "malformed"}]),
    ]:
        add(
            f"bad-order-{key}-{len(tests)}",
            [fact(0, {**ORDER, key: value}), fact(1, TRACK)],
            outcome="hold",
        )
    for key, value in [
        ("pol", "WRONG"),
        ("pol", ["CNNGB"]),
        ("pod", {}),
        ("pod", "CNNGB"),
        ("status", "DELIVERED"),
        ("events", []),
        ("eta", "2026-12-20"),
        ("events", [{**TRACK["events"][0], "eventType": "EQUIPMENT"}]),
    ]:
        add(
            f"bad-tracking-{key}-{len(tests)}",
            [fact(0, ORDER), fact(1, {**TRACK, key: value})],
            outcome="hold",
        )
    lines = run_db("\n".join(sql))
    for name, expected in tests.items():
        assert lines.pop(0) == name, (name, lines[:2])
        if expected == "absent":
            assert not lines or not lines[0].startswith("{"), name
            continue
        line = lines.pop(0)
        row = json.loads(line)
        erp = row.get("erp")
        ref = "FI-1007" if name.startswith("fisher-") else "RO-1013"
        body, reason = choose_shipping(erp, ref, arrival=expected != "order")
        full, code = automatic(
            backend, row, row["inbound_text"], ref, turn=2 if name.startswith("same-ticket-") else 1
        )
        assert "SO-2026-" not in line and "NOT-PUBLIC" not in line, (name, row)
        if erp:
            assert "so_no" not in erp["order"] and "mode" not in (erp["tracking"] or {})
        if expected == "blocked":
            assert erp is None, (name, row)
        if expected in ("blocked", "hold"):
            assert not body and reason.startswith("erp_"), (name, body, reason)
            assert not full and code not in ("shipping_summary", "ai_text"), (name, full, code)
            continue
        assert row["trusted"] and row["autonomous"] and row["delivery"] == "sent", (name, row)
        assert row.get("draft") is None and row["draft_checked"] is True, (name, row)
        if expected in ("delivered", "claim"):
            assert (
                body == "Your sample order FI-1007 has been delivered."
                and reason == "shipping_summary"
            ), (name, reason, body)
            if expected == "claim":
                assert code == "ai_text" and full.startswith("Which item was damaged"), (
                    name,
                    code,
                    full,
                )
            else:
                assert code == "shipping_summary" and full.startswith(body), (name, code, full)
            continue
        assert reason == "shipping_summary" and body.startswith(
            "Your sample order RO-1013 has shipped."
        ), (name, body, reason)
        assert full and code == "shipping_summary", (name, full, code)
        assert ("firm arrival date" in full) == (name == "same-ticket-new-facts"), (name, full)
        assert erp and erp["order"]["po_no"] == "RO-1013", (name, row)
        assert erp["order"]["milestones"] == EVENTS and erp["order"]["versioned"] is True
        if expected == "tracking":
            assert erp["tracking"]["events"] == TRACK["events"]
        else:
            assert erp["tracking"] is None
        assert "NOT-PUBLIC" not in line
    assert not lines, lines
    print(
        "PASS PostgreSQL 17 isolated listener: raw facts denied, restricted columns allowed,",
        len(tests),
        "cases, actual QUERY, choose_shipping, automatic, deterministic PII and injection guards",
    )


if __name__ == "__main__":
    main()
