# Use unittest assertions so these tests run without pytest.
# ruff: noqa: PT009
"""Offline tests for a supervisor replying to a held email.

The gateway, receipt ledger, queue, worker checks and MIME serialization run
together. The console API, model verdicts, mailbox and provider authentication
are fixtures. All databases and role tokens are local to one test.
"""

import asyncio
import json
import secrets
import smtplib
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import broker
import desk_policy
import desk_send
import gateway
import mail_service
import mailio
import pair
import transcript

BUYER = "buyer@example.org"
SUBJECT = "Shipment status for PO RO-1013"
QUESTIONS = (
    "Has PO RO-1013 shipped?",
    "Do you have a firm delivery date?",
    "Could a supervisor review my options if it is delayed?",
)
ANSWERS = ("Your sample order RO-1013 has shipped.", "We have no firm arrival date.")
TEXT = "Thanks for your message. I am reviewing your request."


def parse(raw):
    return BytesParser(policy=policy.default).parsebytes(raw)


class CaptureSMTP(smtplib.SMTP):
    """Exercise smtplib.send_message without connecting to a server."""

    def __init__(self):
        super().__init__(local_hostname="localhost")
        self.ehlo_resp = b"OK"
        self.sent = []

    def sendmail(self, address, recipients, data, *args, **kwargs):
        self.sent.append((address, recipients, data))
        return {}

    def quit(self):
        pass


class Mailbox:
    """Read-only IMAP subset used in the listener's final verification."""

    def __init__(self, address):
        self.address = address
        self.inbox = {}
        self.sent = {}
        self.validity = 11

    def select(self, name, readonly):
        if not readonly or name not in ("INBOX", '"[Gmail]/Sent Mail"'):
            raise AssertionError("Unexpected mailbox selection")
        self.messages = self.inbox if name == "INBOX" else self.sent
        return "OK", []

    def response(self, key):
        value = self.validity if key == "UIDVALIDITY" else 21
        return "OK", [str(value).encode()]

    def uid(self, action, *args):
        if action == "SEARCH":
            if self.messages is self.inbox and args == (None, "TO", self.address):
                found = self.inbox.keys()
            elif self.messages is self.sent and args[:3] == (None, "HEADER", "In-Reply-To"):
                parent = args[-1].strip('"')
                found = [
                    uid for uid, raw in self.sent.items() if parse(raw)["In-Reply-To"] == parent
                ]
            else:
                raise AssertionError("Unexpected mailbox search")
            return "OK", [b" ".join(str(uid).encode() for uid in found)]
        uid, query = args
        if action != "FETCH" or "BODY.PEEK" not in query:
            raise AssertionError("Expected a read-only fetch")
        message = self.messages[int(uid)]
        data = message.partition(b"\r\n\r\n")[0] + b"\r\n\r\n" if "[HEADER]" in query else message
        return "OK", [(f"1 (UID {uid} RFC822.SIZE {len(message)} ".encode(), data)]

    def logout(self):
        pass


class ManualReply(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "enabled").touch()
        self.now = pair.now()
        self.ticket, self.user, self.suggestion = (str(uuid4()) for _ in range(3))
        self.path = broker.TICKETS + "/" + self.ticket
        self.workspace = secrets.token_hex(24)
        self.alias = "hl" + secrets.token_hex(12)
        self.box = Mailbox(pair.ADDRESS.format(self.alias))
        self.smtp = CaptureSMTP()
        self.records, self.chain, self.checks = [], [], []
        self.checked = dict(findings=[], model_check="checked", model_findings=[])
        self.backend = SimpleNamespace(
            linked=True,
            host="api",
            guards=SimpleNamespace(
                injection=lambda _: SimpleNamespace(suspected=False),
                pii=lambda *args, **kwargs: False,
            ),
        )
        roles = {role: "hlpat_" + secrets.token_urlsafe(32) for role in ("sam", "fei")}
        for module, name, value in (
            (gateway, "DB", root / "visitors.sqlite"),
            (gateway, "TOKENS", roles),
            (pair, "DB", root / "exchange.sqlite"),
            (mail_service.old, "DATA", root),
            (mail_service.b, "DB", root / "bridge.sqlite"),
            (mail_service.b, "ACTIVE", root / "enabled"),
            (mail_service, "PENDING", {}),
            (pair, "now", lambda: self.now),
            (mail_service.b, "now", lambda: self.now),
            (broker, "_request", self.upstream),
            (mailio, "_authenticated", lambda msg, sender: sender == BUYER),
            (mailio, "_imap", lambda _: self.box),
            (mailio, "_smtp", lambda _: self.smtp),
            (desk_send, "_messages", AsyncMock(return_value=self.records)),
        ):
            self.enterContext(patch.object(module, name, value))
        network = self.enterContext(patch("socket.create_connection", side_effect=AssertionError))
        self.addCleanup(network.assert_not_called)
        pair.init()
        mail_service.init()
        with mail_service.old.private() as db:
            db.execute("UPDATE mailbox SET validity=?, cursor=20", (self.box.validity,))
        with closing(sqlite3.connect(gateway.DB)) as db, db:
            db.executescript("""
                CREATE TABLE visits(sid TEXT PRIMARY KEY, workspace TEXT UNIQUE,
                    role TEXT, expires INTEGER);
                CREATE TABLE tickets(ticket TEXT PRIMARY KEY, workspace TEXT);
                CREATE TABLE usage(bucket TEXT PRIMARY KEY, n INTEGER, expires INTEGER);
            """)
            self.cookie = gateway.rotate(db, self.workspace, "sam", self.now + 3600)[1].split(";")[
                0
            ]
        self.row = dict(
            id=self.ticket,
            ticket_no=42,
            status="human_review",
            flags=[],
            buyer_id=mail_service.BUYERS["RO-1013"][0],
            escalated_to=None,
            assignee=None,
            held_reply=None,
            has_held_reply=False,
            executed_actions=[],
            approvals=[],
            messages=[],
            drafts=[],
            waits_for="review",
        )
        self.prepare_thread()
        self.confirm = dict(
            message_id=self.mid, reply_id=str(uuid4()), reply_text=TEXT, confirmed_amounts=[]
        )

    def prepare_thread(self):
        """Two automatic replies and a third, still unanswered message."""
        buyer, address = mail_service.BUYERS["RO-1013"]
        pair.register(self.workspace, self.alias, self.now + 1500)
        for i, question in enumerate(QUESTIONS):
            final = i == len(QUESTIONS) - 1
            msg = EmailMessage(policy=policy.SMTP)
            msg["Delivered-To"] = msg["To"] = self.box.address
            msg["Return-Path"] = f"<{BUYER}>"
            msg["From"] = BUYER
            msg["Message-ID"] = f"<q-{i}@example.org>"
            msg["Subject"] = ("Re: " if i else "") + SUBJECT
            if i:
                msg["In-Reply-To"] = self.chain[-1]
                msg["References"] = " ".join(self.chain)
            msg.set_content(question)
            raw = self.box.inbox[i + 1] = msg.as_bytes()
            identity = (self.alias, BUYER, str(msg["Message-ID"]))
            mail = mailio._plain(raw, identity, (lambda *args: True) if i else None)
            self.assertTrue(mailio.verified(mail))
            mail.bind_ancestry(lambda ids: list(ids) == self.chain)
            key = mail_service.reserve(mail, lambda _: True)
            self.assertIsNotNone(key)
            uid = uuid4()
            self.mid = str(uid)
            internal = mail_service.dialog.internal(key)
            prefix = "Regarding PO RO-1013:\n\n" if i else f"Subject: {SUBJECT}\n\n"
            self.records.append(
                dict(
                    id=uid,
                    message_id=internal,
                    in_reply_to=self.records[-1]["message_id"] if i else None,
                    body_text=prefix + question + "\r\n",
                    verified=True,
                    done=True,
                    injection="false",
                    from_addr=address,
                    buyer_id=buyer,
                )
            )
            self.row["messages"].append(
                dict(
                    id=self.mid,
                    direction="inbound",
                    sender_verified=True,
                    from_ticket_buyer=True,
                    processed_at="2030-01-01T00:00:00Z",
                    from_addr=address,
                    classification={"injection_suspected": False},
                )
            )
            with pair.transaction() as db:
                db.execute(
                    "UPDATE exchange SET state='received',reply='',reason='' WHERE alias=?",
                    (self.alias,),
                )
            ticket = (self.ticket, self.row["ticket_no"], self.mid)
            self.assertTrue(
                transcript.begin(self.alias, ticket, i + 1, mail.subject, question, self.now, 0)
            )
            if final:
                mail_service.update(None, "review", "human_review", mid=key)
                transcript.finish(self.alias, self.mid, "review", "human_review")
                break
            body = ANSWERS[i]
            with pair.transaction() as db:
                db.execute(
                    "UPDATE exchange SET state='sending',reply=? WHERE alias=?", (body, self.alias)
                )
                transcript.claim(db, ticket, uuid4())
            mail_service.update(None, "sending", "test", mid=key)
            parent = mailio.new_thread_id()
            mailio.send(None, mail, body, thread_id=parent)
            self.box.sent[i + 1] = self.smtp.sent.pop()[2]
            self.chain.extend([identity[2], parent])
            mail_service.update(None, "sent", "test", mid=key)
            transcript.finish(
                self.alias, self.mid, "sent", "gmail_accepted_thread_ai_text", accepted=body
            )
            self.row["messages"].append(
                dict(id=str(uuid4()), direction="outbound", body_text="Internal only")
            )

    def upstream(self, token, method, path, data=None):
        if path == broker.ME:
            return dict(user_id=self.user, name="Sam", roles=["supervisor"])
        if method == "GET" and path == self.path:
            return deepcopy(self.row)
        if method == "GET" and path == self.path + "/reply-target":
            return dict(message_id=self.mid, to_addr=mail_service.BUYERS["RO-1013"][1])
        if method == "POST" and path == self.path + "/takeover":
            self.row.update(assignee=dict(name="Sam", user_id=self.user), status="in_progress")
            return dict(ticket_id=self.ticket, assignee_id=self.user, open_approvals=[])
        if method == "POST" and path == self.path + "/reply-check":
            self.checks.append(data["reply_text"])
            return deepcopy(self.checked)
        if (method, path) in (
            ("POST", self.path + "/draft-requests"),
            ("GET", self.path + "/draft-requests/" + self.suggestion),
        ):
            ready = method == "GET"
            return dict(
                id=self.suggestion,
                message_id=self.mid,
                status="ready" if ready else "queued",
                body_text=TEXT if ready else None,
                language="en",
                findings=[],
                reason=None,
            )
        raise AssertionError((method, path))

    def request(self, suffix, data=None, *, method="POST", status=200, cookie=None):
        raw = b"" if data is None else broker._encode(data)
        headers = {
            "host": gateway.HOST,
            "origin": gateway.SITE,
            "x-harborline-client": "192.0.2.1",
            "x-harborline-console": "1",
            "content-type": "application/json",
            "content-length": str(len(raw)),
            "cookie": cookie or self.cookie,
        }
        path = suffix if suffix.startswith("/experience/") else self.path + suffix
        scope = dict(
            type="http",
            method=method,
            raw_path=path.encode(),
            query_string=b"",
            headers=[(k.encode(), v.encode()) for k, v in headers.items()],
        )
        chunks = iter(range(0, max(len(raw), 1), 3001))
        response = []

        async def receive():
            start = next(chunks)
            return dict(
                type="http.request",
                body=raw[start : start + 3001],
                more_body=start + 3001 < len(raw),
            )

        async def send(event):
            response.append(event)

        asyncio.run(gateway.app(scope, receive, send))
        if status is None:
            return response[0]["status"]
        result = json.loads(response[1]["body"])
        self.assertEqual(response[0]["status"], status, str(result)[:200])
        return result

    def status(self):
        return self.request("/experience/email/status", method="GET")

    def take(self):
        self.assertEqual(self.request("/takeover")["assignee_id"], self.user)

    def submit(self):
        self.assertTrue(self.request("/replies", self.confirm)["send_enqueued"])
        self.assertEqual(self.status()["state"], "sending")
        self.assertFalse(self.smtp.sent)

    def consume(self):
        desk_send.advance(mail_service, self.backend, None)
        return self.status()

    def assert_receipt(self, text, assisted=False):
        self.submit()
        # Only an active review may pass the normal request size limit.
        duplicate_status = 413 if len(broker._encode(self.confirm)) > broker.MAX_BODY else 422
        self.request("/replies", self.confirm, status=duplicate_status)
        self.assertEqual(len(self.request("", method="GET")["messages"]), 5)
        view = self.consume()
        self.assertEqual(view["state"], "sent")
        self.assertFalse(view["can_reply"])
        self.consume()
        self.assertEqual(len(self.smtp.sent), 1)
        _, recipients, raw = self.smtp.sent[0]
        self.assertEqual(recipients, [BUYER])
        msg = parse(raw)
        self.assertFalse(msg.defects)
        self.assertEqual(msg["To"], BUYER)
        self.assertIsNone(msg["Cc"])
        self.assertIsNone(msg["Bcc"])
        self.assertEqual(msg["Subject"], "Re: " + SUBJECT)
        self.assertEqual(msg["In-Reply-To"], "<q-2@example.org>")
        self.assertEqual(msg["References"].split(), [*self.chain, "<q-2@example.org>"])
        self.assertEqual(msg["Auto-Submitted"], "no")
        actual = msg.get_content().replace("\r\n", "\n").removesuffix("\n")
        self.assertEqual(actual, desk_policy.render(text.replace("\r\n", "\n").strip(), assisted))
        self.assertEqual(actual, view["reply"])
        self.assertEqual(actual, view["turns"][-1]["outbound"])
        ticket = self.request("", method="GET")
        self.assertEqual(ticket["status"], "resolved")
        self.assertEqual(len(ticket["messages"]), 6)
        self.assertEqual(ticket["messages"][-1]["body_text"], actual)
        self.assertNotIn(BUYER, json.dumps(ticket))
        self.assertNotIn("Internal only", json.dumps(ticket))

    def test_takeover_and_preview_do_not_send(self):
        self.request("/reply-target", method="GET", status=422)
        self.take()
        self.take()
        result = self.request("/reply-check", {"reply_text": TEXT})
        self.assertFalse(result["findings"])
        self.assertEqual(self.consume()["state"], "review")
        self.assertFalse(self.smtp.sent)

    def test_ai_draft_edit_rechecks_and_preserves_thread(self):
        self.take()
        draft = self.request("/draft-requests", {"instruction": "Explain the estimated arrival."})
        proposal = self.request("/draft-requests/" + draft["id"], method="GET")
        self.request("/reply-check", {"reply_text": proposal["body_text"]})
        text = (
            "您好\uff01\r\n\r\n订单 RO-1013 已发货。预计到港日为 2030-01-03\uff0c实际时间可能调整。"
        )
        self.confirm.update(reply_text=text, suggestion_id=proposal["id"])
        self.assert_receipt(text, assisted=True)
        self.assertEqual(self.checks, [TEXT, text.replace("\r\n", "\n")])

    def test_direct_send_long_unicode(self):
        self.take()
        text = "状态更新。\n" * 3333 + "谢谢"
        self.assertEqual(len(text), 20_000)
        self.confirm["reply_text"] = text
        self.assert_receipt(text)
        self.assertEqual(self.checks, [text])

    def test_recent_preview_is_not_send_authority_even_for_unchanged_text(self):
        self.take()
        self.checked["findings"] = [
            dict(effect="warning", check="wrong_language", detail="Review language.")
        ]
        self.request("/reply-check", {"reply_text": TEXT})
        self.assert_receipt(TEXT)
        self.assertEqual(self.checks, [TEXT, TEXT])

    def test_erp_changed_after_successful_preview_without_ticket_edit(self):
        self.take()
        self.request("/reply-check", {"reply_text": TEXT})
        self.checked["model_findings"] = [
            dict(check="unsupported_claim", detail="The order record has changed.")
        ]
        self.request("/replies", self.confirm, status=422)
        self.assertEqual(self.checks, [TEXT, TEXT])
        self.assertIsNone(desk_policy.next_order())
        self.assertFalse(self.smtp.sent)

    def test_changed_evidence_rechecked(self):
        self.take()
        self.request("/reply-check", {"reply_text": TEXT})
        self.row["updated_at"] = "2030-01-01T00:01:00Z"
        self.checked["model_findings"] = [
            dict(check="unsupported_claim", detail="Verify the date.")
        ]
        self.request("/replies", self.confirm, status=422)
        self.assertEqual(self.checks, [TEXT, TEXT])
        self.assertIsNone(desk_policy.next_order())

    def test_model_unavailable(self):
        self.take()
        self.checked["model_check"] = "not_checked"
        self.request("/replies", self.confirm, status=422)
        self.assertEqual(self.consume()["state"], "review")
        self.assertFalse(self.smtp.sent)

    def test_restricted_case_and_financial_commitments(self):
        self.row["approvals"] = [{"id": str(uuid4())}]
        self.request("/takeover", status=422)
        self.row["approvals"].clear()
        self.take()
        for text in (
            "We have approved a refund.",
            "您的退款已到账。",
            "A 20% discount is guaranteed.",
        ):
            with self.subTest(text=text):
                self.request("/replies", {**self.confirm, "reply_text": text}, status=422)
        self.assertIsNone(desk_policy.next_order())

    def test_wrong_session_role_or_message(self):
        with closing(sqlite3.connect(gateway.DB)) as db, db:
            other = gateway.rotate(db, secrets.token_hex(24), "sam", self.now + 1800)[1].split(";")[
                0
            ]
        self.request("/takeover", cookie=other, status=404)
        self.take()
        self.request("/replies", {**self.confirm, "message_id": str(uuid4())}, status=422)
        with closing(sqlite3.connect(gateway.DB)) as db, db:
            db.execute("UPDATE visits SET role='fei' WHERE workspace=?", (self.workspace,))
        self.request("/replies", self.confirm, status=403)
        self.request("/reply-check", {"reply_text": "文" * 2000}, status=413)
        self.assertIsNone(desk_policy.next_order())

    def test_one_confirmation_and_one_claim(self):
        self.take()
        with ThreadPoolExecutor(2) as pool:
            attempts = [
                pool.submit(self.request, "/replies", self.confirm, status=None) for _ in range(2)
            ]
            self.assertEqual(sorted(task.result() for task in attempts), [200, 422])
            order = desk_policy.next_order()
            self.assertEqual(sorted(pool.map(desk_policy.claim, (order, order))), [False, True])

    def assert_failed_without_send(self):
        result = self.consume()
        self.assertEqual(result["state"], "failed")
        self.assertFalse(result["turns"][-1]["outbound"])
        self.consume()
        self.assertFalse(self.smtp.sent)

    def test_later_email_prevents_delivery(self):
        self.take()
        self.submit()
        self.box.inbox[4] = self.box.inbox[3]
        self.assert_failed_without_send()

    def test_prior_receipt_mismatch(self):
        self.take()
        self.submit()
        self.box.sent[1] = self.box.sent[2]
        self.assert_failed_without_send()

    def test_already_answered_in_sent_mail(self):
        self.take()
        self.submit()
        existing = parse(self.box.sent[2])
        existing.replace_header("In-Reply-To", "<q-2@example.org>")
        self.box.sent[3] = existing.as_bytes(policy=policy.SMTP)
        self.assert_failed_without_send()

    def test_changed_ticket_during_mailbox_check(self):
        self.take()
        self.submit()
        desk_send._messages.side_effect = [self.records, self.records[:-1]]
        self.assert_failed_without_send()

    def test_expired_send_order(self):
        self.take()
        self.submit()
        self.now += desk_policy.SEND_TTL + 1
        self.assert_failed_without_send()

    def test_smtp_auth_failure(self):
        self.take()
        self.submit()
        with patch.object(mailio, "_smtp", side_effect=mailio.MailError("smtp_auth")):
            self.assert_failed_without_send()

    def test_lost_smtp_response_is_never_retried(self):
        self.take()
        self.submit()
        self.smtp.sendmail = Mock(side_effect=TimeoutError)
        self.assertEqual(self.consume()["state"], "uncertain")
        self.assertFalse(self.consume()["turns"][-1]["outbound"])
        self.smtp.sendmail.assert_called_once()

    def test_restart_before_claim(self):
        self.take()
        self.submit()
        mail_service.init()
        self.assert_failed_without_send()

    def test_restart_after_claim(self):
        self.take()
        self.submit()
        self.assertTrue(desk_policy.claim(desk_policy.next_order()))
        mail_service.init()
        self.assertEqual(self.consume()["state"], "uncertain")
        self.assertFalse(self.smtp.sent)


if __name__ == "__main__":
    unittest.main()
