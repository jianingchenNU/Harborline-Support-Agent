# ruff: noqa: PT018
"""M6.3: the SMTP adapter behind `OutboundMail`, against a local socket stub (aiosmtpd is not a
dependency). Interface: `fakes/m63_env.py`. Research fact: stdlib `smtplib` run in
`asyncio.to_thread`, no new dependency.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Iterator
from uuid import uuid4

import pytest

from agent.outbound import OutboundEmail, OutboundMail
from common.errors import HarborlineError
from fakes.m63_env import FakeSmtpServer, Late

smtp_mod = Late("agent.outbound_smtp")
out_mod = Late("agent.outbound")


def SmtpOutboundMail(*a: object, **kw: object) -> OutboundMail:
    return smtp_mod.SmtpOutboundMail(*a, **kw)  # type: ignore[no-any-return]


TICKET = uuid4()
FROM = "support@harborline.example"


def mail(**kw: object) -> OutboundEmail:
    base: dict[str, object] = {
        "to": "anna.berg@nordhavn.example",
        "subject": "[HL-#100231] Re: Your shipment",
        "body_text": "Your order is on its way.\n\nThis reply was written by an AI assistant.\n"
        "Reply with the word HUMAN to reach a person.",
        "in_reply_to": "<buyer-9@nordhavn.example>",
        "references": ("<buyer-1@nordhavn.example>", "<buyer-9@nordhavn.example>"),
        "ticket_id": TICKET,
    }
    return OutboundEmail(**{**base, **kw})  # type: ignore[arg-type]


@pytest.fixture
def server() -> Iterator[FakeSmtpServer]:
    with FakeSmtpServer() as s:
        yield s


def adapter(server: FakeSmtpServer, **kw: object) -> SmtpOutboundMail:
    return SmtpOutboundMail("127.0.0.1", server.port, FROM, **kw)  # type: ignore[arg-type]


def test_the_email_model_carries_references_and_stays_frozen() -> None:
    m = mail()
    assert m.references == ("<buyer-1@nordhavn.example>", "<buyer-9@nordhavn.example>")
    assert (
        OutboundEmail(to="a@b.example", subject="s", body_text="b", ticket_id=TICKET).references
        == ()
    )
    with pytest.raises(Exception):  # noqa: B017, PT011 - frozen model
        m.to = "x@y.example"  # type: ignore[misc]


async def test_the_adapter_satisfies_the_port(server: FakeSmtpServer) -> None:
    port: OutboundMail = adapter(server)
    assert isinstance(await port.send(mail()), str)


async def test_one_message_with_the_threading_headers_and_the_returned_message_id(
    server: FakeSmtpServer,
) -> None:
    returned = await adapter(server).send(mail())
    (got,) = server.received
    msg = got.message()
    assert got.rcpt_to == ["anna.berg@nordhavn.example"] and got.mail_from == FROM
    assert msg["To"] == "anna.berg@nordhavn.example" and msg["From"] == FROM
    assert msg["Subject"] == "[HL-#100231] Re: Your shipment"
    assert msg["In-Reply-To"] == "<buyer-9@nordhavn.example>"
    assert msg["References"] == "<buyer-1@nordhavn.example> <buyer-9@nordhavn.example>"
    assert msg["Message-ID"] == returned
    assert re.fullmatch(r"<[0-9a-f]{16,}@harborline\.example>", returned), returned
    assert msg["Date"]
    body = msg.get_content()
    assert "written by an AI assistant" in body and "HUMAN" in body
    assert msg.get_content_type() == "text/plain"


async def test_references_default_to_the_in_reply_to(server: FakeSmtpServer) -> None:
    await adapter(server).send(mail(references=()))
    (got,) = server.received
    assert got.message()["References"] == "<buyer-9@nordhavn.example>"


async def test_a_mail_without_a_parent_has_neither_header(server: FakeSmtpServer) -> None:
    await adapter(server).send(mail(in_reply_to=None, references=()))
    msg = server.received[0].message()
    assert msg["In-Reply-To"] is None and msg["References"] is None


async def test_every_send_gets_its_own_message_id(server: FakeSmtpServer) -> None:
    ids = {await adapter(server).send(mail()) for _ in range(3)}
    assert len(ids) == 3


async def test_non_ascii_text_survives(server: FakeSmtpServer) -> None:
    await adapter(server).send(mail(body_text="Ihre Bestellung ist unterwegs: Grüße, 日本語\n"))
    assert "Grüße, 日本語" in server.received[0].message().get_content()


@pytest.mark.parametrize(
    "bad", ["x\r\nBcc: evil@x.example", "x\nBcc: evil@x.example", "x\rBcc: evil@x.example"]
)
async def test_a_line_break_in_a_header_value_never_makes_a_header(
    server: FakeSmtpServer, bad: str
) -> None:
    for kw in ({"subject": bad}, {"in_reply_to": bad}):
        try:
            await adapter(server).send(mail(**kw))
        except HarborlineError:
            continue  # refusing it is as good as neutralising it
    for got in server.received:
        assert got.message()["Bcc"] is None and got.rcpt_to == ["anna.berg@nordhavn.example"]


async def test_a_recipient_with_a_line_break_is_refused_and_nothing_is_sent(
    server: FakeSmtpServer,
) -> None:
    with pytest.raises(HarborlineError):
        await adapter(server).send(mail(to="anna.berg@nordhavn.example\r\nBcc: evil@x.example"))
    assert server.received == []


@pytest.mark.parametrize("stage", ["rcpt", "data", "drop"])
async def test_a_refusal_or_a_dropped_connection_raises_outbound_failed(stage: str) -> None:
    with FakeSmtpServer(fail=stage) as server, pytest.raises(out_mod.OutboundFailed) as caught:
        await adapter(server).send(mail(body_text="SECRET-BODY-TEXT"))
    err = caught.value
    assert isinstance(err, HarborlineError)
    assert err.details["ticket_id"] == str(TICKET) and isinstance(err.details["cause"], str)
    shown = f"{err} {err.details}"
    assert "SECRET-BODY-TEXT" not in shown and "anna.berg" not in shown


async def test_nothing_listening_raises_outbound_failed() -> None:
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    with pytest.raises(out_mod.OutboundFailed):
        await SmtpOutboundMail("127.0.0.1", free, FROM).send(mail())


async def test_a_server_that_never_answers_times_out_as_outbound_failed() -> None:
    with FakeSmtpServer(fail="hang") as server:
        started = time.monotonic()
        with pytest.raises(out_mod.OutboundFailed):
            await SmtpOutboundMail("127.0.0.1", server.port, FROM, timeout=0.5).send(mail())
        assert time.monotonic() - started < 5


async def test_the_event_loop_is_not_blocked_while_the_server_is_slow() -> None:
    with FakeSmtpServer(fail="hang") as server:
        ticks = 0

        async def ticker() -> None:
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1

        task = asyncio.create_task(ticker())
        with pytest.raises(out_mod.OutboundFailed):
            await SmtpOutboundMail("127.0.0.1", server.port, FROM, timeout=0.6).send(mail())
        task.cancel()
    assert ticks >= 10  # the loop kept running during the 0.6 s wait (smtplib ran in a thread)
