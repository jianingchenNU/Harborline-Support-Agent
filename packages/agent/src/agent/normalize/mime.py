"""Raw MIME → text body, HTML body and attachments. Never raises on odd input.

The first `text/plain` part that is not an attachment is the body; an HTML-only message is
converted with `html_to_text`. Every other leaf part is an attachment (inline images included);
an attached email (`message/*`) is one attachment, its inner parts are not walked.
"""

from __future__ import annotations

import email
import email.policy
import hashlib
from dataclasses import dataclass, field
from email.message import Message
from typing import Any, cast

from agent.normalize.text import html_to_text

_FALLBACK_CHARSETS = ("utf-8", "cp1252")
_MAX_FILENAME = 255


@dataclass(frozen=True)
class ParsedAttachment:
    filename: str
    mime: str  # lower-case, as declared by the sender
    data: bytes = field(repr=False)
    size: int
    sha256: str


@dataclass(frozen=True)
class ParsedEmail:
    subject: str | None
    text_body: str
    html_body: str | None
    attachments: list[ParsedAttachment]


def _decode(payload: bytes, charset: str | None) -> str:
    for name in (charset, *_FALLBACK_CHARSETS):
        if not name:
            continue
        try:
            return payload.decode(name)
        except (LookupError, UnicodeDecodeError, ValueError):
            continue
    return payload.decode("utf-8", errors="replace")


def _clean(text: str) -> str:
    """NUL cannot be stored in Postgres text; line ends become `\\n`."""
    return text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")


def _payload_bytes(part: Message) -> bytes:
    try:
        payload = part.get_payload(decode=True)
    except Exception:
        return b""
    return payload if isinstance(payload, bytes) else b""


def _filename(part: Message, index: int) -> str:
    try:
        name = part.get_filename()
    except Exception:
        name = None
    if not isinstance(name, str):
        name = ""
    # Base name only, no control characters: the name is shown to people and stored as text.
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable()).strip()
    return name[:_MAX_FILENAME] or f"attachment-{index + 1}"


def _children(part: Message) -> list[Message]:
    payload: Any = part.get_payload() if part.is_multipart() else None
    if not isinstance(payload, list):
        return []
    items = cast("list[Any]", payload)
    return [p for p in items if isinstance(p, Message)]


def _leaf_parts(msg: Message) -> list[Message]:
    """Leaf parts in document order; an attached message is a leaf, an empty or broken
    multipart container is nothing."""
    leaves: list[Message] = []
    stack: list[Message] = [msg]
    while stack:
        part = stack.pop()
        if part.get_content_maintype() == "multipart":
            stack.extend(reversed(_children(part)))
        else:
            leaves.append(part)
    return leaves


def _is_attachment(part: Message) -> bool:
    try:
        disposition = part.get_content_disposition()
        has_name = part.get_filename() is not None
    except Exception:
        return True
    return (
        disposition == "attachment"
        or has_name
        or part.get_content_type() not in ("text/plain", "text/html")
    )


def _attachment(part: Message, index: int) -> ParsedAttachment:
    if part.get_content_maintype() == "message" and part.is_multipart():
        inner = _children(part)
        data = inner[0].as_bytes() if inner else b""
    else:
        data = _payload_bytes(part)
    return ParsedAttachment(
        filename=_filename(part, index),
        mime=part.get_content_type().lower(),
        data=data,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )


def _subject(msg: Message) -> str | None:
    try:
        value = msg.get("Subject")
    except Exception:
        return None
    if value is None:
        return None
    return " ".join(_clean(str(value)).split()) or None


def _parse(raw: bytes) -> ParsedEmail:
    msg: Message = email.message_from_bytes(raw, policy=email.policy.default)
    plain: str | None = None
    html: str | None = None
    attachments: list[ParsedAttachment] = []
    for part in _leaf_parts(msg):
        if _is_attachment(part):
            attachments.append(_attachment(part, len(attachments)))
            continue
        text = _clean(_decode(_payload_bytes(part), part.get_content_charset()))
        if part.get_content_type() == "text/html":
            html = text if html is None else html
        else:
            plain = text if plain is None else plain
    if plain is None:
        plain = html_to_text(html) if html is not None else ""
    return ParsedEmail(
        subject=_subject(msg), text_body=plain, html_body=html, attachments=attachments
    )


def parse_email(raw: bytes) -> ParsedEmail:
    """Parse one RFC 5322 message. Hostile or broken input gives an empty result, not an error."""
    try:
        return _parse(raw)
    except Exception:  # the stdlib parser raises assorted errors on hostile input
        return ParsedEmail(subject=None, text_body="", html_body=None, attachments=[])


__all__ = ["ParsedAttachment", "ParsedEmail", "parse_email"]
