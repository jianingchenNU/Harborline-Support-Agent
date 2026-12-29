"""Gmail's per-message receipt ledger, separate from the simulated agent outbox.

No real address, Gmail Message-ID, mailbox alias, raw RFC822 or access token.
The gateway checks the visitor's existing exchange ownership for every read.
Only the listener commits receipts. An attempt is not a delivery.
"""

import re
from uuid import UUID

import desk_policy
import pair

TTL = 14400
TERMINAL = {"sent", "uncertain", "failed", "review", "limited"}


def init():
    with pair.transaction() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS mail_turns(
          seq INTEGER NOT NULL, ticket TEXT NOT NULL, ordinal INTEGER NOT NULL,
          message_id TEXT NOT NULL UNIQUE, draft_id TEXT NOT NULL DEFAULT '',
          inbound TEXT NOT NULL, subject TEXT NOT NULL, received INTEGER NOT NULL,
          offset INTEGER NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
          outbound TEXT NOT NULL DEFAULT '', completed INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(seq,ordinal), UNIQUE(ticket,ordinal),
          CHECK (state IN ('analyzing','sending','sent','review','failed','limited','uncertain')),
          CHECK ((state='sent')=(length(outbound)>0)))""")
        sweep(db)


def sweep(db):
    # The same sweep is run on idle polls as well as active requests.
    db.execute(
        "DELETE FROM mail_turns WHERE received<=? OR NOT EXISTS "
        "(SELECT 1 FROM exchange x WHERE x.seq=mail_turns.seq AND x.ticket_id=mail_turns.ticket)",
        (pair.now() - TTL,),
    )


def recover():
    # pair.recover() has already stopped interrupted work. Never infer success.
    with pair.transaction() as db:
        db.execute(
            """UPDATE mail_turns SET
             reason=CASE state WHEN 'sending' THEN 'interrupted_during_smtp'
                         ELSE 'interrupted_before_smtp' END,
             state=CASE state WHEN 'sending' THEN 'uncertain' ELSE 'failed' END,completed=?
             WHERE state IN ('analyzing','sending')""",
            (pair.now(),),
        )
        sweep(db)


def begin(alias, ticket, ordinal, subject, inbound, received, offset):
    tid, n, mid = str(ticket[0]), ticket[1], str(ticket[2])
    if (
        str(UUID(tid)) != tid
        or str(UUID(mid)) != mid
        or type(n) is not int
        or n < 1
        or not 1 <= ordinal <= 20
        or type(offset) is not int
        or len(subject) > 240
        or len(inbound) > 3000
        or not inbound
        or "@" in subject + inbound
    ):
        return False
    with pair.transaction() as db:
        row = db.execute(
            """SELECT seq,ticket_id,ticket_no FROM exchange x WHERE alias=?
           AND state='received' AND expires>?
           AND seq=(SELECT max(seq) FROM exchange WHERE owner=x.owner)""",
            (alias, pair.now()),
        ).fetchone()
        if not row or not pair.DB.with_name("enabled").is_file():
            return False
        seq = row["seq"]
        if ordinal == 1:
            if row["ticket_id"] is not None:
                return False
        else:
            if (row["ticket_id"], row["ticket_no"]) != (tid, n):
                return False
            prev = db.execute(
                "SELECT ordinal,state FROM mail_turns WHERE seq=? AND ticket=? "
                "ORDER BY ordinal DESC LIMIT 1",
                (seq, tid),
            ).fetchone()
            if not prev or tuple(prev) != (ordinal - 1, "sent"):
                return False
        db.execute(
            """INSERT INTO mail_turns(seq,ticket,ordinal,message_id,subject,inbound,
                 received,offset,state)
                      VALUES(?,?,?,?,?,?,?,?,'analyzing')""",
            (seq, tid, ordinal, mid, subject, inbound, received, offset),
        )
        db.execute(
            "UPDATE exchange SET state='analyzing',ticket_id=?,ticket_no=? WHERE seq=?",
            (tid, n, seq),
        )
        return True


def claim(db, ticket, draft_id):
    # Within the same transaction as the exchange's exclusive sending claim.
    if (
        not draft_id
        or db.execute(
            """UPDATE mail_turns SET state='sending',draft_id=?
            WHERE ticket=? AND message_id=? AND state='analyzing' AND completed=0""",
            (str(draft_id), str(ticket[0]), str(ticket[2])),
        ).rowcount
        != 1
    ):
        raise pair.Conflict


def finish(alias, message_id, state, reason, draft_id="", accepted=""):
    if state not in TERMINAL or not re.fullmatch("[a-z0-9_]{1,96}", reason):
        raise pair.Conflict
    if (state == "sent") != bool(accepted):
        raise pair.Conflict
    with pair.transaction() as db:
        row = db.execute(
            """SELECT x.seq,x.state,x.reply,t.state AS turn_state,t.ticket
            FROM exchange x JOIN mail_turns t ON t.seq=x.seq AND t.ticket=x.ticket_id
            WHERE x.alias=? AND t.message_id=?""",
            (alias, str(message_id)),
        ).fetchone()
        if (
            not row
            or row["state"] != row["turn_state"]
            or row["state"] not in ("sending", "analyzing")
        ):
            raise pair.Conflict
        if (
            (state in ("sent", "uncertain") and row["state"] != "sending")
            or (
                state == "sent"
                and (row["reply"].strip() != accepted or not reason.startswith("gmail_accepted_"))
            )
            or (state in ("review", "limited") and row["state"] != "analyzing")
        ):
            raise pair.Conflict
        db.execute(
            """UPDATE mail_turns SET state=?,reason=?,completed=?,outbound=?,
             draft_id=CASE WHEN draft_id='' THEN ? ELSE draft_id END
             WHERE seq=? AND message_id=?""",
            (state, reason, pair.now(), accepted, str(draft_id or ""), row["seq"], str(message_id)),
        )
        db.execute(
            """UPDATE exchange SET state=?,reason=?,reply=?,approval='',approved_hash=''
                      WHERE seq=?""",
            (state, reason, accepted, row["seq"]),
        )


def read(workspace, ticket_id):
    with pair.transaction() as db:
        x = db.execute(
            """SELECT seq,state,reason,expires,ticket_no FROM exchange
              WHERE owner=? AND ticket_id=?""",
            (pair.owner(workspace), str(ticket_id)),
        ).fetchone()
        if not x:
            return None
        result = dict(x)
        result["desk_available"] = bool(desk_policy.current(db, workspace, str(ticket_id)))
        rows = db.execute(
            """SELECT ordinal,message_id,draft_id,subject,inbound,received,offset,
             state,reason,completed,outbound FROM mail_turns WHERE seq=? AND ticket=? AND received>?
             ORDER BY ordinal""",
            (result.pop("seq"), str(ticket_id), pair.now() - TTL),
        ).fetchall()
        result["turns"] = []
        for r in rows:
            item = dict(r)
            result["offset"] = item.pop("offset")
            if item["outbound"]:
                topic = re.sub(
                    r"^(?:re\s*:\s*)+", "", item["subject"].strip(), flags=re.I | re.ASCII
                )
                item["outbound_subject"] = (
                    "Harborline | Your demo support request"
                    if item["reason"] == "historical_gmail_accepted_classic"
                    else ("Re: " + topic).strip()
                )
            result["turns"].append(item)
        return result


def shipped(alias, ticket, ordinal):
    """A positive finding already released to this same verified thread."""
    with pair.transaction() as db:
        r = db.execute(
            """SELECT t.outbound FROM exchange x JOIN mail_turns t
                    ON t.seq=x.seq AND t.ticket=x.ticket_id
                    WHERE x.alias=? AND t.ticket=? AND x.ticket_no=? AND t.ordinal=?
                    AND t.state='sent' AND x.expires>? AND x.state='received'""",
            (alias, str(ticket[0]), ticket[1], ordinal, pair.now()),
        ).fetchone()
        if not r:
            return False
        first = r[0].split("\n", 1)[0]
        return bool(
            re.fullmatch(
                r"(?:Yes, )?(?:your |the )?(?:sample )?order (?:PO )?RO-1013 "
                r"has (?:already )?shipped[.](?: We are still waiting for a firm arrival date[.])?",
                first,
                re.I | re.ASCII,
            )
        )
