# ruff: noqa: PT018
"""parse_email: MIME → text body, HTML body and attachments. Never raises on odd input."""

from __future__ import annotations

import base64
import hashlib
from email.header import Header
from email.message import EmailMessage
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.agent_api import agent_module
from fakes.eml import build_eml, build_eml_with_attachments

mime: Any = agent_module("normalize.mime")

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256))


def _alternative() -> bytes:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = "a@x.example", "b@y.example", "Hi"
    msg["Message-ID"] = "<alt@x.example>"
    msg.set_content("Plain version of the text.\n")
    msg.add_alternative("<html><body><p>HTML <b>version</b></p></body></html>", subtype="html")
    return msg.as_bytes()


def test_multipart_alternative_prefers_the_plain_part() -> None:
    parsed = mime.parse_email(_alternative())
    assert parsed.text_body.strip() == "Plain version of the text."
    assert "<b>version</b>" in parsed.html_body
    assert parsed.attachments == []


def test_html_only_message_is_converted_to_text() -> None:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = "a@x.example", "b@y.example", "Hi"
    msg.set_content("<html><body><p>Where is PO NH-4471?</p><script>x()</script></body></html>")
    msg.replace_header("Content-Type", 'text/html; charset="utf-8"')
    parsed = mime.parse_email(msg.as_bytes())
    assert "Where is PO NH-4471?" in parsed.text_body
    assert "<p>" not in parsed.text_body and "x()" not in parsed.text_body
    assert parsed.html_body is not None and "<p>" in parsed.html_body


def test_plain_message_has_no_html_body() -> None:
    parsed = mime.parse_email(build_eml(message_id="<p@x.example>", body="Just text.\n"))
    assert parsed.text_body.strip() == "Just text."
    assert parsed.html_body is None
    assert parsed.subject == "Question"


def test_base64_attachment_is_decoded_with_size_and_sha256() -> None:
    raw = build_eml_with_attachments(
        message_id="<att@x.example>", attachments=[("Photo.PNG", "IMAGE/PNG", PNG)]
    )
    (att,) = mime.parse_email(raw).attachments
    assert att.filename == "Photo.PNG"
    assert att.mime == "image/png"  # lower-case
    assert att.data == PNG
    assert att.size == len(PNG)
    assert att.sha256 == hashlib.sha256(PNG).hexdigest()


def test_two_attachments_keep_their_order() -> None:
    raw = build_eml_with_attachments(
        message_id="<att2@x.example>",
        attachments=[("a.txt", "text/plain", b"one"), ("b.csv", "text/csv", b"x,y\n1,2\n")],
    )
    parsed = mime.parse_email(raw)
    assert [a.filename for a in parsed.attachments] == ["a.txt", "b.csv"]
    assert "Pallet 3 arrived crushed" in parsed.text_body


def test_rfc2047_subject_is_decoded() -> None:
    subject = Header("Bestellung für PO NH-4471", "utf-8").encode()
    assert "=?" in subject
    raw = build_eml(message_id="<s@x.example>", subject=subject)
    assert mime.parse_email(raw).subject == "Bestellung für PO NH-4471"


def test_latin1_body_quoted_printable_is_decoded() -> None:
    raw = (
        b"Message-ID: <l1@x.example>\nFrom: a@x.example\nTo: b@y.example\nSubject: Gr=FC=DFe\n"
        b"MIME-Version: 1.0\nContent-Type: text/plain; charset=iso-8859-1\n"
        b"Content-Transfer-Encoding: quoted-printable\n\n"
        b"Sehr geehrte Damen und Herren, Gr=FC=DFe und Dank f=FCr die M=E4ngelliste.\n"
    )
    assert "Grüße und Dank für die Mängelliste." in mime.parse_email(raw).text_body


def test_latin1_body_eight_bit_is_decoded() -> None:
    raw = (
        b"Message-ID: <l2@x.example>\nFrom: a@x.example\nTo: b@y.example\nSubject: x\n"
        b"MIME-Version: 1.0\nContent-Type: text/plain; charset=iso-8859-1\n"
        b"Content-Transfer-Encoding: 8bit\n\n" + "Café crème".encode("latin-1") + b"\n"
    )
    assert "Café crème" in mime.parse_email(raw).text_body


def test_base64_utf8_body_is_decoded() -> None:
    payload = base64.encodebytes("Zażółć gęślą jaźń".encode()).decode()
    raw = (
        "Message-ID: <b64@x.example>\nFrom: a@x.example\nTo: b@y.example\nSubject: x\n"
        "MIME-Version: 1.0\nContent-Type: text/plain; charset=utf-8\n"
        f"Content-Transfer-Encoding: base64\n\n{payload}"
    ).encode()
    assert "Zażółć gęślą jaźń" in mime.parse_email(raw).text_body


def test_garbage_does_not_raise() -> None:
    for raw in (
        b"",
        b"\x00\x01\x02",
        b"\xff\xfe not mime at all",
        b"Content-Type: multipart/mixed",
    ):
        parsed = mime.parse_email(raw)
        assert isinstance(parsed.text_body, str)
        assert isinstance(parsed.attachments, list)


def test_unknown_charset_and_broken_base64_do_not_raise() -> None:
    raw = (
        b"From: a@x.example\nSubject: x\nMIME-Version: 1.0\n"
        b"Content-Type: text/plain; charset=no-such-charset\n\nbody \xe9\xe8\n"
    )
    assert isinstance(mime.parse_email(raw).text_body, str)
    broken = (
        b"From: a@x.example\nSubject: x\nMIME-Version: 1.0\n"
        b"Content-Type: multipart/mixed; boundary=B\n\n--B\nContent-Type: text/plain\n\nhi\n"
        b"--B\nContent-Type: image/png; name=a.png\nContent-Transfer-Encoding: base64\n"
        b"Content-Disposition: attachment; filename=a.png\n\n!!!notbase64!!!\n--B--\n"
    )
    assert isinstance(mime.parse_email(broken).attachments, list)


@settings(max_examples=60, deadline=None)
@given(st.binary(max_size=400))
def test_property_arbitrary_bytes_never_raise(raw: bytes) -> None:
    parsed = mime.parse_email(raw)
    assert isinstance(parsed.text_body, str)
