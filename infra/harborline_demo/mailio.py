"""Single-consumer Gmail adapter. Never marks mail read or retries a submission."""

from __future__ import annotations

import errno
import imaplib
import re
import secrets
import smtplib
import socket
import ssl
import time
import unicodedata
from collections.abc import Callable
from contextlib import suppress
from email import policy
from email.errors import MessageError
from email.message import EmailMessage
from email.parser import BytesHeaderParser, BytesParser
from email.utils import formatdate, make_msgid

ACCOUNT = "harborlineexample@gmail.com"
MAILBOX_CONFIGURED = False
_LOCAL = ACCOUNT.partition("@")[0]
_ADDR = re.compile(re.escape(_LOCAL) + r"\+(hl[0-9a-f]{24})@gmail\.com")
_ID = re.compile(r"<[A-Za-z0-9_.!#$%&'*+/=?^{}|~-]{1,180}@[a-zA-Z0-9.-]{1,120}>")
_OUR_ID = re.compile(r"<hl\.[a-f0-9]{32}@gmail\.com>")
_PREFIX = re.compile(r"^(?:re\s*:\s*)+", re.I | re.ASCII)
_AUTOMATIC = re.compile(r"^(?:fw|fwd|auto(?:matic)?[ -]?reply|out of office)\s*:", re.I)
_Followup = Callable[[str, str, str, str], bool]
_MAX_SIZE = 96 * 1024
_MAX_HEADER = 32 * 1024
_BLOCK = {
    "cc",
    "bcc",
    "sender",
    "in-reply-to",
    "references",
    "precedence",
    "feedback-id",
    "return-receipt-to",
    "disposition-notification-to",
    "x-loop",
    "x-failed-recipients",
    "x-forwarded-to",
    "x-forwarded-for",
    "x-original-to",
    "errors-to",
    "mailing-list",
}
_PARSER_ERRORS = (
    ValueError,
    TypeError,
    MessageError,
    AttributeError,
    LookupError,
    RecursionError,
    OverflowError,
    AssertionError,
)
_cached = None
_until = 0.0
_SMTP_HOST = "smtp.gmail.com"
_smtp_port = 465


class MailError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class _Verified(dict):
    """Keep the immutable reply headers out of the mutable analysis payload."""

    __slots__ = ("__source", "__untrusted_refs", "__verified_refs", "inline")

    def __init__(self, alias, sender, text, message_id, subject="", parent_mid="", refs=()):
        if not _safe_subject(subject, bool(parent_mid)) or (
            parent_mid and not _OUR_ID.fullmatch(parent_mid)
        ):
            raise ValueError("invalid subject")
        super().__init__(alias=alias, sender=sender, text=text, message_id=message_id)
        self.__source = ((alias, sender, message_id), subject, parent_mid)
        self.__untrusted_refs = tuple(refs)
        self.__verified_refs = (parent_mid,) if parent_mid else ()
        self.inline = False

    @property
    def original(self):
        return self.__source[0]

    @property
    def subject(self):
        return self.__source[1]

    @property
    def parent_mid(self):
        return self.__source[2]

    @property
    def references(self):
        return self.__verified_refs

    def bind_ancestry(self, matches):
        # A truncated or altered chain loses the optional ancestors, never the
        # verified immediate parent. Do not propagate arbitrary sender IDs.
        chain = self.__untrusted_refs
        if (
            self.parent_mid
            and chain
            and chain[-1] == self.parent_mid
            and all(_ID.fullmatch(item) for item in chain)
            and matches(chain)
        ):
            self.__verified_refs = chain


def new_thread_id() -> str:
    """Unpredictable real outbound Message-ID. The caller records success only after send."""
    return f"<hl.{secrets.token_hex(16)}@gmail.com>"


def normalized_subject(subject: str) -> str:
    """Exact, case-sensitive comparison after folding and reply-prefix normalization."""
    clean = _PREFIX.sub("", subject.strip(), count=1)
    return unicodedata.normalize("NFC", " ".join(clean.split()))


def _safe_subject(value, following=False):
    # Validate the decoded, unfolded value before trimming. A second encoded
    # word inside it could be decoded as a different header by EmailMessage.
    return (
        type(value) is str
        and len(value) <= (196 if following else 180)
        and not re.search(
            r"[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]"
            r"|=\?[^?\s]+\?[bqBQ]\?.*?\?=",
            value,
        )
    )


def _one(msg, key):
    fields = msg.get_all(key, [])
    if len(fields) != 1 or fields[0].defects:
        return ""
    return str(fields[0]).strip()


def _address(msg, key):
    fields = msg.get_all(key, [])
    if (
        len(fields) != 1
        or fields[0].defects
        or len(fields[0].addresses) != 1
        or any(g.display_name is not None for g in fields[0].groups)
    ):
        return ""
    addr = fields[0].addresses[0]
    user, host = addr.username, addr.domain.lower()
    if (
        not re.fullmatch(r"[A-Za-z0-9_+%'.-]{1,64}", user)
        or user.startswith(".")
        or user.endswith(".")
        or ".." in user
        or len(user) + len(host) > 253
        or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
    ):
        return ""
    return user + "@" + host


def _authenticated(msg, sender):
    # Trust only the topmost Authentication-Results (never ARC or a later
    # sender-supplied result). Read raw ASCII, without decoding encoded words.
    raw, hop = "", ""
    for key, value in msg.raw_items():
        key = key.lower()
        if key == "received":
            hop = value
        if key == "authentication-results":
            raw = value
            break
        if key in {"from", "to", "subject", "date", "message-id"}:
            return False
    if not re.search(r"(?i)\bby\s+mx\.google\.com\s", hop) or not raw.isascii() or len(raw) > 5000:
        return False
    # Gmail folds comments containing nested text, sometimes even semicolons.
    for _ in range(6):
        raw = re.sub(r"\([^()]*\)", " ", raw)
    if "(" in raw or ")" in raw:
        return False
    parts = [" ".join(p.lower().split()) for p in raw.split(";")]
    if parts[0] != "mx.google.com":
        return False
    domain = sender.partition("@")[2]
    dmarc, aligned = False, False
    reported = ""
    spf, dkim = [], []
    for part in parts[1:]:
        tokens = part.split()
        if not tokens:
            continue
        method, attrs = tokens[0], tokens[1:]
        if method.startswith("dmarc="):
            names = [a.partition("=")[2] for a in attrs if a.startswith("header.from=")]
            if dmarc or method != "dmarc=pass" or len(names) != 1:
                return False
            reported = names[0]
            dmarc = True
        if method.startswith("spf="):
            identities = [a for a in attrs if a.startswith("smtp.mailfrom=")]
            spf.append(method == "spf=pass" and identities == ["smtp.mailfrom=" + sender.lower()])
        if method.startswith("dkim="):
            dkim.append(method == "dkim=pass")
        if method == "spf=pass" and "smtp.mailfrom=" + sender.lower() in attrs:
            aligned = True
        if method == "dkim=pass" and (
            "header.i=@" + domain in attrs
            or "header.d=" + domain in attrs
            or "header.i=" + sender.lower() in attrs
        ):
            aligned = True
    if not dmarc:
        return False
    if reported == domain:
        return aligned
    # A receiver can report a parent in header.from for a subdomain sender.
    # Never authorize by suffix or DKIM alone. We require the receiving MX's
    # explicit DMARC pass, an exact SPF match to the complete sender address
    # (which _identity also binds to Return-Path), and a DKIM pass together.
    return (
        spf == [True]
        and dkim == [True]
        and len(msg.get_all("Authentication-Results", [])) == 1
        and "." in reported
        and domain.endswith("." + reported)
    )


def _identity(msg, *, following=False):
    blocked = _BLOCK.difference({"in-reply-to", "references"}) if following else _BLOCK
    if msg.defects or any(
        k.lower() in blocked
        or k.lower().startswith(("list-", "resent-", "x-auto", "x-mailing-list"))
        for k in msg
    ):
        return None
    if "Auto-Submitted" in msg and _one(msg, "Auto-Submitted").lower() != "no":
        return None
    recipient = _address(msg, "To").lower()
    alias = _ADDR.fullmatch(recipient)
    if not alias or _one(msg, "Delivered-To").lower() != recipient:
        return None
    sender = _address(msg, "From")
    if not sender or ("Reply-To" in msg and _address(msg, "Reply-To") != sender):
        return None
    # A direct human sender should have the same bounce and visible address.
    if _one(msg, "Return-Path").lower() != "<" + sender.lower() + ">":
        return None
    name, domain = sender.lower().split("@")
    base = name.split("+", 1)[0].replace(".", "").replace("-", "").replace("_", "")
    if (domain in {"gmail.com", "googlemail.com"} and base == _LOCAL) or base.startswith(
        ("mailerdaemon", "postmaster", "noreply", "donotreply", "bounce", "autoresponder", "daemon")
    ):
        return None
    mid = _one(msg, "Message-ID")
    if not _ID.fullmatch(mid) or not _authenticated(msg, sender):
        return None
    return alias[1], sender, mid


def _reply_headers(msg, identity):
    """Only a direct answer to our own Message-ID, still requiring the broker lookup."""
    parent = _one(msg, "In-Reply-To")
    headers = msg.get_all("Subject", [])
    if (
        not _OUR_ID.fullmatch(parent)
        or parent == identity[2]
        or len(headers) != 1
        or headers[0].defects
    ):
        return None
    subject = str(headers[0])
    if not _safe_subject(subject, True) or not _PREFIX.match(subject.strip()):
        return None
    topic = normalized_subject(subject)
    if len(topic) > 180 or _AUTOMATIC.match(topic):
        return None
    if "References" in msg:
        raw = _one(msg, "References")
        if not raw or not raw.isascii() or len(raw) > 8192:
            return None
        refs = raw.split()
        if (
            not 1 <= len(refs) <= 40
            or refs[-1] != parent
            or identity[2] in refs
            or len(set(refs)) != len(refs)
            or any(not _ID.fullmatch(r) for r in refs)
        ):
            return None
    return identity[0], identity[1], topic, parent


def _reply_text(plain):
    """Keep inline questions, but hold ambiguous quote boundaries for review."""
    lines = plain.splitlines()
    fresh = []
    quoted = inline = False
    skip = 0
    for pos, line in enumerate(lines):
        if pos < skip:
            continue
        stripped = line.strip()
        if stripped.startswith(">"):
            quoted = True
            continue
        # Unmarked Outlook history cannot be distinguished from a new answer.
        if re.match(r"(?i)^(?:-{2,}\s*original message\s*-{2,}|from:|发件人[:\uff1a])", stripped):
            break
        if re.match(
            r"(?i)^(?:(?:-{2,}\s*)?(?:forwarded message\b|转发的邮件|轉寄的郵件)"
            r"|begin forwarded message:|fwd?\s*:)",
            stripped,
        ):
            return "", False
        attribution = r"(?i)(?:\bwrote\s*:|写道\s*[:\uff1a]|寫道\s*[:\uff1a])\s*$"
        fragment = stripped[:1024]
        end = pos + 1
        if not stripped.endswith(("?", "\uff1f", "!", "\uff01")) and re.match(
            r"(?i)^(?:on\s|在|于|\d{4}年|harborline demo\b)", stripped
        ):
            # Do not cut a real question like "On what date did it ship?"
            # merely because the attribution begins a line or two later.
            for folded in lines[pos + 1 : pos + 5]:
                if (
                    re.search(attribution, fragment)
                    or not folded.strip()
                    or re.match(r"(?i)^(?:on\s|>)", folded.lstrip())
                ):
                    break
                fragment += " " + folded[:512]
                end += 1
        if re.search(attribution, fragment):
            while end < len(lines) and not lines[end].strip():
                end += 1
            if end == len(lines) or not lines[end].lstrip().startswith(">"):
                break
            skip = end
            continue
        if (
            _LOCAL in stripped.lower()
            or "harborline ai demo" in stripped.lower()
            or "this is an automated simulation" in stripped.lower()
        ):
            # An unrecognized pasted address or footer could be a partially
            # quoted message. Hold it instead of replaying its previous text.
            return "", False
        if quoted and stripped:
            inline = True
        fresh.append(line)
    return "\n".join(fresh).strip(), inline


def _new_text(plain):
    return _reply_text(plain)[0]


def _plain(raw, expected, accept_followup: _Followup | None = None):
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    following = "In-Reply-To" in msg and callable(accept_followup)
    if not expected or _identity(msg, following=following) != expected:
        return None
    thread = _reply_headers(msg, expected) if following else None
    if following and not thread:
        return None
    if msg.get_content_type() not in {"text/plain", "multipart/alternative", "multipart/mixed"}:
        return None
    plain = None
    for number, part in enumerate(msg.walk()):
        kind = part.get_content_type()
        if (
            number > 8
            or part.get_filename() is not None
            or part.is_attachment()
            or part.defects
            or kind not in {"text/plain", "text/html", "multipart/alternative", "multipart/mixed"}
        ):
            return None
        if kind == "text/plain":
            if plain is not None:
                return None
            plain = part.get_content(errors="strict").strip()
            if part.defects:
                return None
    subjects = msg.get_all("Subject", [])
    if len(subjects) > 1 or (subjects and subjects[0].defects):
        return None
    decoded_subject = str(subjects[0]) if subjects else ""
    if not plain or not _safe_subject(decoded_subject, following):
        return None
    subject = decoded_subject.strip()
    inline = False
    if following:
        plain, inline = _reply_text(plain)
    elif re.match(r"(?i)^re\s*:", subject) or _AUTOMATIC.match(subject):
        return None
    if not plain or len(plain) > 2600:
        return None
    text = f"Subject: {subject}\n\n{plain}" if subject and not following else plain
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
        return None
    alias, sender, mid = expected
    if thread and accept_followup(*thread) is not True:
        return None
    refs = _one(msg, "References").split() if thread else []
    result = _Verified(alias, sender, text, mid, decoded_subject, thread[3] if thread else "", refs)
    result.inline = inline
    return result


def _imap(password):
    if not MAILBOX_CONFIGURED:
        raise MailError("unconfigured_mailbox")
    try:
        client = imaplib.IMAP4_SSL(
            "imap.gmail.com", 993, timeout=15, ssl_context=ssl.create_default_context()
        )
    except Exception:
        raise MailError("imap_unavailable") from None
    try:
        client.login(ACCOUNT, password)
        return client
    except Exception as exc:
        _close_imap(client)
        auth = isinstance(exc, imaplib.IMAP4.error) and not isinstance(exc, imaplib.IMAP4.abort)
        raise MailError("imap_auth" if auth else "imap_unavailable") from None


def _close_imap(client):
    with suppress(Exception):
        client.logout()


def _select(client):
    try:
        if client.select("INBOX", readonly=True)[0] != "OK":
            raise ValueError()
        validity, next_uid = (int(client.response(key)[1][0]) for key in ("UIDVALIDITY", "UIDNEXT"))
        if min(validity, next_uid) < 1:
            raise ValueError()
        return validity, next_uid
    except Exception:
        raise MailError("imap_select") from None


def _request(client, *args):
    try:
        result, data = client.uid(*args)
        if result != "OK":
            raise ValueError()
        return data
    except Exception:
        raise MailError("imap_fetch") from None


def _fetch(client, uid, header):
    limit = _MAX_HEADER if header else _MAX_SIZE
    part = "HEADER" if header else ""
    query = f"(UID RFC822.SIZE BODY.PEEK[{part}]<0.{limit + 1}>)"
    data = _request(client, "FETCH", str(uid), query)
    if not data or data == [None]:  # Expunged between SEARCH and FETCH.
        return None
    chunks = [piece for piece in data if isinstance(piece, tuple)]
    if len(chunks) != 1:
        raise MailError("imap_fetch")
    meta, raw = chunks[0]
    # Servers may put UID and RFC822.SIZE after the literal.
    meta += b" " + b" ".join(x for x in data if isinstance(x, bytes) and not x[:1].isdigit())
    found = re.search(rb"\bUID (\d+)\b", meta)
    size = re.search(rb"\bRFC822\.SIZE (\d+)\b", meta)
    if not found or int(found[1]) != uid or not size:
        raise MailError("imap_fetch")
    if int(size[1]) > _MAX_SIZE or len(raw) > limit:
        return None
    return raw


def _read(client, uid, accept_alias, accept_followup: _Followup | None = None):
    headers = _fetch(client, uid, True)
    if not headers:
        return None
    try:
        msg = BytesHeaderParser(policy=policy.default).parsebytes(headers)
        following = "In-Reply-To" in msg and callable(accept_followup)
        identity = _identity(msg, following=following)
        thread = _reply_headers(msg, identity) if identity and following else None
    except _PARSER_ERRORS:
        return None
    if not identity or (accept_alias and not accept_alias(identity[0])):
        return None
    if following and (not thread or accept_followup(*thread) is not True):
        return None
    raw = _fetch(client, uid, False)
    if not raw:
        return None
    try:
        # Reparse the body and re-bind to the previously authorized headers.
        # The external callback runs just once, before any body is fetched.
        result = _plain(raw, identity, (lambda *args: args == thread) if thread else None)
        return result if result and bool(result.parent_mid) == following else None
    except _PARSER_ERRORS:
        return None


def poll(
    password: str,
    validity: int,
    cursor: int,
    handle: Callable[[int, int, dict | None], None],
    accept_alias: Callable[[str], bool] | None = None,
    accept_followup: _Followup | None = None,
) -> tuple[int, int]:
    """The cursor is the last consumed UID. Save it only after successful handling."""
    global _cached, _until
    if _cached is not None and time.monotonic() > _until:
        _close_imap(_cached)
        _cached = None
    if _cached is None:
        _cached = _imap(password)
        _until = time.monotonic() + 1200
    try:
        current, next_uid = _select(_cached)
        if not validity or validity != current:
            return current, next_uid - 1
        if cursor >= next_uid - 1:
            return current, cursor
        end = min(cursor + 256, next_uid - 1)
        data = _request(_cached, "SEARCH", None, "UID", f"{cursor + 1}:{end}")
        if not data or not isinstance(data[0], bytes):
            raise MailError("imap_fetch")
        try:
            uids = sorted(set(map(int, data[0].split())))
        except ValueError:
            raise MailError("imap_fetch") from None
        if any(uid <= cursor or uid > end for uid in uids):
            raise MailError("imap_fetch")
        for uid in uids[:12]:
            handle(current, uid, _read(_cached, uid, accept_alias, accept_followup))
        return current, uids[11] if len(uids) > 12 else end
    except Exception:
        _close_imap(_cached)
        _cached = None
        raise


def _close_smtp(client):
    with suppress(Exception):
        client.quit()
    with suppress(Exception):
        client.close()


def _why(exc):
    # The peer's SMTP banner and TLS exceptions are not safe diagnostics.
    if isinstance(exc, socket.gaierror):
        return "dns"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "certificate"
    if isinstance(exc, ssl.SSLError):
        return "tls"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, ConnectionRefusedError):
        return "refused"
    if isinstance(exc, ConnectionResetError):
        return "reset"
    if getattr(exc, "errno", None) in (errno.EHOSTUNREACH, errno.ENETUNREACH):
        return "noroute"
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return "unsupported"
    if isinstance(exc, smtplib.SMTPServerDisconnected):
        return "disconnected"
    if isinstance(exc, smtplib.SMTPResponseException):
        return "rejected"
    return "error"


def _open_smtp():
    """Find a verified submission service before offering any credentials."""
    global _smtp_port
    failures = {}
    for port in (_smtp_port, 587 if _smtp_port == 465 else 465):
        client = None
        stage = "setup"
        try:
            ctx = ssl.create_default_context()
            # Pass the hostname to both constructors for SNI and certificate
            # verification. socket.create_connection tries each resolved address.
            stage = "connect"
            client = (
                smtplib.SMTP_SSL(_SMTP_HOST, 465, timeout=8, context=ctx)
                if port == 465
                else smtplib.SMTP(_SMTP_HOST, 587, timeout=8)
            )
            if port == 587:
                stage = "starttls"
                client.starttls(context=ctx)
            stage = "ehlo"
            code, _ = client.ehlo()
            if code != 250:
                raise smtplib.SMTPHeloError(code, b"")
            if "PLAIN" not in client.esmtp_features.get("auth", "").upper().split():
                raise smtplib.SMTPNotSupportedError()
            client.sock.settimeout(15)
            _smtp_port = port
            return client
        except Exception as exc:
            failures[port] = stage + "_" + _why(exc)
            if client is not None:
                with suppress(Exception):
                    client.close()
    raise MailError(f"smtp_465_{failures[465]}_587_{failures[587]}")


def smtp_check() -> str:
    """Check Gmail TLS, greeting and AUTH advertisement without trying to log in."""
    try:
        client = _open_smtp()
    except MailError as exc:
        return exc.code
    _close_smtp(client)
    return f"ok_{_smtp_port}"


def _smtp(password):
    if not MAILBOX_CONFIGURED:
        raise MailError("unconfigured_mailbox")
    client = _open_smtp()
    try:
        # smtplib.login retries other strategies after authentication errors.
        # Issue one PLAIN authentication over the verified, encrypted connection.
        def plain(challenge=None):
            if challenge is not None:
                raise smtplib.SMTPAuthenticationError(535, b"")
            return "\0" + ACCOUNT + "\0" + password

        code, _ = client.auth("PLAIN", plain)
        if code != 235:
            raise smtplib.SMTPAuthenticationError(code, b"")
        return client
    except Exception as exc:
        _close_smtp(client)
        code = (
            "smtp_auth"
            if isinstance(exc, smtplib.SMTPAuthenticationError)
            else f"smtp_{_smtp_port}_auth_{_why(exc)}"
        )
        raise MailError(code) from None


def probe(password: str) -> None:
    client = _imap(password)
    try:
        _select(client)
    finally:
        _close_imap(client)
    _close_smtp(_smtp(password))


def verified(mail):
    return (
        type(mail) is _Verified
        and _safe_subject(mail.subject, bool(mail.parent_mid))
        and mail.original == (mail.get("alias"), mail.get("sender"), mail.get("message_id"))
    )


# Manual copy is validated by the confirmation ledger (20k user characters
# plus its fixed signature and demo notice). Keep the automatic limit separate.
_MAX_MANUAL = 20_000 + 512


def manual_body(reply: str) -> bool:
    return (
        type(reply) is str
        and 0 < len(reply) <= _MAX_MANUAL
        and reply == reply.strip()
        and not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]", reply)
    )


def send(
    password: str, mail: dict, reply: str, *, thread_id: str | None = None, manual: bool = False
) -> None:
    if type(manual) is not bool or (manual and (not thread_id or not manual_body(reply))):
        raise MailError("reply_invalid")
    if (
        not verified(mail)
        or not isinstance(reply, str)
        or not reply.strip()
        or (not manual and len(reply) > 4000)
        or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", reply)
    ):
        raise MailError("reply_invalid")
    alias, sender, mid = mail.original
    if (mail.parent_mid and thread_id is None) or (
        thread_id is not None
        and (
            type(thread_id) is not str
            or not _OUR_ID.fullmatch(thread_id)
            or thread_id in (*mail.references, mid)
            or not re.fullmatch(r"hl[a-f0-9]{24}", alias)
        )
    ):
        raise MailError("reply_invalid")
    msg = EmailMessage(policy=policy.SMTP)
    msg["From"] = f"Harborline Demo <{ACCOUNT}>"
    msg["To"] = sender
    if thread_id is not None:
        msg["Reply-To"] = f"{_LOCAL}+{alias}@gmail.com"
    topic = _PREFIX.sub("", mail.subject.lstrip(), count=1) if mail.parent_mid else mail.subject
    msg["Subject"] = "Re: " + topic if topic else "Re:"
    msg["Date"] = formatdate(localtime=False, usegmt=True)
    msg["Message-ID"] = thread_id or make_msgid(domain="gmail.com")
    msg["In-Reply-To"] = mid
    msg["References"] = " ".join((*mail.references, mid))
    msg["Auto-Submitted"] = "no" if manual else "auto-replied"
    msg["X-Auto-Response-Suppress"] = "All"
    if manual:
        # MIME base64 wraps even a single 20k-character paragraph safely.
        # Pass bytes so Python does not reinterpret Unicode separators as LF.
        data = (reply + "\n").replace("\n", "\r\n").encode("utf-8")
        msg.set_content(
            data, maintype="text", subtype="plain", cte="base64", params={"charset": "utf-8"}
        )
    else:
        msg.set_content(reply.strip(), charset="utf-8")
    client = _smtp(password)
    try:
        if client.send_message(msg, from_addr=ACCOUNT, to_addrs=[sender]):
            raise MailError("smtp_send")
    except Exception:
        raise MailError("smtp_send") from None
    finally:
        _close_smtp(client)
