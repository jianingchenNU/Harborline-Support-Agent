"""Loader for the `.eml` fixtures under tests/fixtures/eml (fictional `.example` domains only)."""

from __future__ import annotations

from collections.abc import Sequence
from email import message_from_bytes
from email.message import EmailMessage, Message
from pathlib import Path

EML_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "eml"


DEFAULT_AUTH_RESULTS = (
    "mx.harborline.example; spf=pass smtp.mailfrom=nordhavn.example;"
    " dkim=pass header.d=nordhavn.example",
)
FAILING_AUTH_RESULTS = (
    "mx.harborline.example; spf=fail smtp.mailfrom=evil.example; dkim=fail header.d=evil.example",
)


def load_eml(name: str) -> bytes:
    """Raw bytes of a fixture, exactly as the file holds them (what the webhook receives)."""
    return (EML_DIR / name).read_bytes()


def parse_eml(raw: bytes) -> Message:
    return message_from_bytes(raw)


def header(raw: bytes, name: str) -> str | None:
    value = parse_eml(raw).get(name)
    return None if value is None else str(value)


def build_eml(
    *,
    message_id: str | None,
    subject: str = "Question",
    sender: str = "anna.berg@nordhavn.example",
    to: str = "support@harborline.example",
    in_reply_to: str | None = None,
    references: str | None = None,
    extra_headers: dict[str, str] | None = None,
    body: str = "Hello,\n\nA question.\n",
    auth_results: Sequence[str] | None = None,
) -> bytes:
    """A small RFC 5322 message (fictional `.example` domains) for tests that need variations.

    `auth_results`: the `Authentication-Results` header values, topmost first (default: one
    header of mx.harborline.example with aligned SPF and DKIM pass; `[]` = none at all)."""
    lines: list[str] = []
    if message_id is not None:
        lines.append(f"Message-ID: {message_id}")
    if in_reply_to is not None:
        lines.append(f"In-Reply-To: {in_reply_to}")
    if references is not None:
        lines.append(f"References: {references}")
    lines += [
        "Date: Wed, 16 Dec 2026 11:59:00 +0000",
        f"From: {sender}",
        f"To: {to}",
        f"Subject: {subject}",
    ]
    ar_values = DEFAULT_AUTH_RESULTS if auth_results is None else auth_results
    lines += [f"Authentication-Results: {v}" for v in ar_values]
    lines += [
        "MIME-Version: 1.0",
        "Content-Type: text/plain; charset=utf-8",
    ]
    lines += [f"{k}: {v}" for k, v in (extra_headers or {}).items()]
    return ("\n".join(lines) + "\n\n" + body).encode()


def build_eml_with_attachments(
    *,
    message_id: str,
    attachments: Sequence[tuple[str, str, bytes]],
    subject: str = "Damaged goods",
    sender: str = "anna.berg@nordhavn.example",
    to: str = "support@harborline.example",
    body: str = "Hello,\n\nPallet 3 arrived crushed, see the attached files.\n",
    extra_headers: dict[str, str] | None = None,
) -> bytes:
    """A multipart/mixed message: a plain-text body plus `(filename, mime, data)` attachments."""
    msg = EmailMessage()
    msg["Message-ID"] = message_id
    msg["Date"] = "Wed, 16 Dec 2026 11:59:00 +0000"
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Authentication-Results"] = (
        "mx.harborline.example; spf=pass smtp.mailfrom=nordhavn.example;"
        " dkim=pass header.d=nordhavn.example"
    )
    for name, value in (extra_headers or {}).items():
        msg[name] = value
    msg.set_content(body)
    for filename, mime, data in attachments:
        maintype, _, subtype = mime.partition("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg.as_bytes()
