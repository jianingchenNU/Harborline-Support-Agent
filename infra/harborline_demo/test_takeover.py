# ruff: noqa: PT009
"""Regression tests for the boundary between the simulated outbox and real Gmail."""

import asyncio
import secrets
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import broker
import desk_policy
import desk_send
import mail_service
import mailgate
import pair
import test_manual
import transcript


class Takeover(unittest.TestCase):
    def review(self, status="resolved", reason="output_guard", *, single=False):
        # Reuse the full ASGI -> SQLite -> in-memory IMAP/SMTP fixture, without
        # inheriting (and rerunning) its tests.
        r = test_manual.ManualReply()
        self.addCleanup(r.doCleanups)
        if single:
            self.enterContext(patch.object(test_manual, "QUESTIONS", ("Has PO RO-1013 shipped?",)))
        r.setUp()
        r.row.update(status=status, status_reason=None)
        with pair.transaction() as db:
            db.execute("UPDATE exchange SET reason=? WHERE ticket_id=?", (reason, r.ticket))
            db.execute("UPDATE mail_turns SET reason=? WHERE message_id=?", (reason, r.mid))
        self.takeovers = 0

        def core(token, method, path, data=None):
            result = r.upstream(token, method, path, data)
            if method == "POST" and path == r.path + "/takeover":
                self.takeovers += 1
                # api.approvals.service.take_over assigns a resolved ticket,
                # but deliberately leaves its internal status resolved.
                if status == "resolved":
                    r.row["status"] = status
                if r.row["held_reply"]:
                    r.row["held_reply"]["release_blocked_by"] = dict(code="not_held", reason=None)
            return result

        self.enterContext(patch.object(broker, "_request", core))
        return r

    def test_first_turn_internal_revision_is_not_a_gmail_reply(self):
        r = self.review(single=True)
        r.row["drafts"] = [
            dict(
                id=str(uuid4()),
                version=version,
                message_id=r.mid,
                status=status,
                delivery={"status": "sent"} if status == "ready" else None,
            )
            for version, status in ((1, "superseded"), (2, "ready"))
        ]
        r.row["messages"].append(
            dict(id=str(uuid4()), direction="outbound", body_text="Internal only")
        )
        self.assertEqual(r.status()["desk_status"], "available")
        r.take()
        self.assertEqual(r.status()["desk_status"], "owned")
        detail = r.request("", method="GET")
        self.assertEqual(len(detail["messages"]), 1)
        self.assertTrue(all(d["delivery"] is None for d in detail["drafts"]))
        r.submit()
        self.assertEqual(r.consume()["state"], "sent")
        self.assertEqual(len(r.smtp.sent), 1)
        self.assertEqual(test_manual.parse(r.smtp.sent[0][2])["In-Reply-To"], "<q-0@example.org>")
        self.assertEqual(r.request("", method="GET")["status"], "resolved")

    def test_filtered_internal_resolution_can_be_taken_once_and_answered(self):
        r = self.review()
        self.assertTrue(r.status()["desk_available"])
        detail = r.request("", method="GET")
        self.assertEqual(detail["status"], "human_review")
        self.assertIn("Take ticket", str(detail["flags"]))
        self.assertEqual(r.request("/takeover")["status"], "in_progress")
        r.take()
        self.assertEqual(self.takeovers, 1)
        self.assertEqual(r.row["status"], "resolved")
        self.assertEqual(r.request("", method="GET")["status"], "in_progress")
        self.assertEqual(r.request("/reply-target", method="GET")["message_id"], r.mid)
        r.assert_receipt(test_manual.TEXT)
        r.request("/takeover", status=422)
        self.assertEqual(len(r.smtp.sent), 1)

    def test_manual_worker_accepts_the_core_resolved_status(self):
        # Exercise the SQL path skipped by the in-memory mailbox fixture.
        conn = MagicMock()
        conn.fetchval = AsyncMock(return_value=True)
        conn.fetch = AsyncMock(return_value=[])
        conn.close = AsyncMock()
        pg = SimpleNamespace(connect=AsyncMock(return_value=conn))
        order = dict(ticket=str(uuid4()), ticket_no=42, user_id=str(uuid4()))
        with patch.dict(sys.modules, {"asyncpg": pg}):
            asyncio.run(desk_send._messages(SimpleNamespace(dsn="test"), order))
        query, _, number, user = conn.fetch.call_args.args
        self.assertIn("'resolved'", query)
        self.assertIn("'in_progress'", query)
        self.assertIn("t.assignee_id=$3", query)
        self.assertEqual((number, user), (42, order["user_id"]))

    def test_replaced_address_has_explanation_and_blocks_old_delivery(self):
        r = self.review()
        new = "hl" + secrets.token_hex(12)
        with patch.object(mailgate, "session", return_value=(new, r.now + 3000)):
            r.request("/experience/email/create", dict(delivery="safe-new-only"), status=409)
            r.request(
                "/experience/email/create", dict(delivery="safe-new-only", replace_ticket=r.ticket)
            )
        self.assertFalse(transcript.read(r.workspace, r.ticket)["desk_available"])
        self.assertIsNone(transcript.read(secrets.token_hex(24), r.ticket))
        self.assertIn("current email address", str(r.request("", method="GET")["flags"]))
        r.request("/takeover", status=422)
        self.assertEqual(r.consume()["state"], "waiting")
        self.assertEqual(transcript.read(r.workspace, r.ticket)["state"], "review")
        self.assertFalse(r.smtp.sent)
        self.assertEqual(r.status()["address"], pair.ADDRESS.format(new))

    def test_restricted_or_unverified_tickets_never_offer_takeover(self):
        r = self.review()
        for field, value in (
            ("status", "escalated"),
            ("status", "closed"),
            ("status", "awaiting_approval"),
            ("buyer_id", None),
            ("flags", ["cross_account_reference"]),
            ("held_reply", {}),
            ("approvals", [{"id": str(uuid4())}]),
            ("executed_actions", [{"id": str(uuid4())}]),
            ("escalated_to", "compliance"),
        ):
            with self.subTest(field=field, value=value), patch.dict(r.row, {field: value}):
                self.assertFalse(r.status()["desk_available"])
                self.assertIn("Read only", str(r.request("", method="GET")["flags"]))
                r.request("/takeover", status=422)
        for value in (None, {"injection_suspected": True}):
            with patch.dict(r.row["messages"][-1], classification=value):
                self.assertFalse(r.status()["desk_available"])
                r.request("/takeover", status=422)
        self.assertEqual(self.takeovers, 0)
        self.assertFalse(r.smtp.sent)

    def test_safe_held_draft_allows_an_independent_checked_reply(self):
        r = self.review(status="human_review", reason="human_review")
        draft = str(uuid4())
        r.row.update(
            status_reason="autonomy_review",
            has_held_reply=True,
            held_reply=dict(
                draft_id=draft,
                message_id=r.mid,
                to_addr=r.row["messages"][-1]["from_addr"],
                reason="autonomy_review",
                release_blocked_by=None,
            ),
            drafts=[dict(id=draft, message_id=r.mid, status="held", delivery=None)],
        )
        for bad in (
            {"message_id": str(uuid4())},
            {"to_addr": "other@example.org"},
            {"reason": "injection_suspected"},
            {"release_blocked_by": {"code": "not_releasable"}},
        ):
            with patch.dict(r.row["held_reply"], bad):
                r.request("/takeover", status=422)
        r.take()
        r.request("/drafts/" + draft + "/release", {}, status=422)
        r.assert_receipt(test_manual.TEXT)
        self.assertEqual(r.checks, [test_manual.TEXT])

    def test_human_latch_allows_only_matching_unclassified_request(self):
        r = self.review(status="human_review", reason="human_review")
        r.row["flags"] = ["human_requested"]
        r.row["messages"][-1]["classification"] = None
        r.request("/takeover", status=422)
        with pair.transaction() as db:
            db.execute("UPDATE mail_turns SET inbound='HUMAN' WHERE message_id=?", (r.mid,))
        r.records[-1].update(injection=None, human_requested=True, body_text="HUMAN\r\n")
        msg = test_manual.parse(r.box.inbox[3])
        msg.set_content("HUMAN")
        r.box.inbox[3] = msg.as_bytes(policy=test_manual.policy.SMTP)
        with patch.dict(r.row, flags=["human_requested", "unverified_sender"]):
            r.request("/takeover", status=422)
        r.take()
        r.assert_receipt(test_manual.TEXT)

    def siblings(self):
        """Last two inbound messages refer to one previously accepted Gmail answer."""
        r = self.review(reason="policy_hold")
        earlier = str(r.records[1]["id"])
        with pair.transaction() as db:
            db.execute(
                "UPDATE mail_turns SET state='review',reason=?,outbound='' WHERE message_id=?",
                (desk_policy.SUPERSEDED, earlier),
            )
        with mail_service.old.private() as db:
            db.execute("UPDATE claims SET result='review' WHERE result='sent' AND rowid=2")
        r.chain = r.chain[:2]
        msg = test_manual.parse(r.box.inbox[3])
        msg.replace_header("In-Reply-To", r.chain[-1])
        msg.replace_header("References", " ".join(r.chain))
        r.box.inbox[3] = msg.as_bytes(policy=test_manual.policy.SMTP)
        return r

    def test_fast_siblings_answer_only_the_latest(self):
        r = self.siblings()
        del r.box.sent[2]
        r.take()
        r.submit()
        self.assertEqual(r.consume()["state"], "sent")
        self.assertEqual(len(r.smtp.sent), 1)
        sent = test_manual.parse(r.smtp.sent[0][2])
        self.assertEqual(sent["In-Reply-To"], "<q-2@example.org>")
        self.assertEqual(sent["References"].split(), [*r.chain, "<q-2@example.org>"])

    def test_fast_siblings_require_absence_of_an_answer_to_both(self):
        r = self.siblings()
        r.take()
        r.submit()
        r.assert_failed_without_send()
