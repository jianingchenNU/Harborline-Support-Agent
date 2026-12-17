"""Sender verification (FR-ID-01, constitution IV): deterministic, fail closed.

A sender is verified only when ALL of these hold:

1. there is exactly one `From` header with exactly one mailbox (no group);
2. the topmost `Authentication-Results` header carrying OUR authserv-id parses (headers of other
   servers are ignored; a header below ours is never read: RFC 8601 §5 makes the border MTA
   delete forged ones and §7.1 tells consumers to ignore them);
3. that header reports `spf=pass` with `smtp.mailfrom` in the From domain, or `dkim=pass` with
   `header.d` equal to the From domain (exact domain: no organizational-domain matching; `dmarc`
   results count for nothing);
4. the contact found for the address has exactly that address and is marked verified.

Every failed rule adds a reason; the identity carries a contact and a buyer only when verified.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from email.errors import ObsoleteHeaderDefect
from email.headerregistry import Group, HeaderRegistry
from typing import cast

from pydantic import BaseModel, ConfigDict

from guards.authres import AuthResults, claimed_authserv_id, parse_authentication_results

FROM_AMBIGUOUS = "from_ambiguous"
AUTH_RESULTS_UNPARSEABLE = "auth_results_unparseable"
NO_TRUSTED_AUTH_RESULTS = "no_trusted_auth_results"
AUTH_NOT_ALIGNED = "auth_not_aligned"
CONTACT_NOT_FOUND = "contact_not_found"
CONTACT_LOOKUP_UNAVAILABLE = "contact_lookup_unavailable"
CONTACT_MISMATCH = "contact_mismatch"
CONTACT_UNVERIFIED = "contact_unverified"

_FOLD = re.compile(r"\r?\n(?=[ \t])")
_HEADERS = HeaderRegistry()


class ContactInfo(BaseModel):
    """A buyer contact as the ERP knows it (`find_contact_by_email`)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    contact_id: str
    buyer_id: str
    email: str
    verified: bool


class SenderIdentity(BaseModel):
    """Who sent ONE message. `contact_id` / `buyer_id` are set only when `verified`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    address: str  # lower-cased From address; "" when From is ambiguous
    verified: bool
    reasons: tuple[str, ...] = ()  # why not verified, in rule order
    spf_aligned: bool = False
    dkim_aligned: bool = False
    contact_id: str | None = None
    buyer_id: str | None = None
    matched_contact_id: str | None = None  # the contact found, verified or not (case file only)
    authserv_id: str  # the authserv-id that was trusted for this decision


def sender_address(from_values: Sequence[str]) -> str | None:
    """The single From mailbox, lower-cased; None unless there is exactly one and it is ASCII.

    Parsed with the stdlib address parser, so a display name that looks like an address never
    becomes the address. Any syntax defect other than obsolete-but-valid syntax is refused."""
    if len(from_values) != 1:
        return None
    value = _FOLD.sub("", from_values[0])
    if "\r" in value or "\n" in value:
        return None
    try:
        header = _HEADERS("From", value)
        defects: list[object] = list(header.defects)
        groups = cast("tuple[Group, ...]", getattr(header, "groups", ()))
        if any(not isinstance(d, ObsoleteHeaderDefect) for d in defects):
            return None
        if len(groups) != 1 or groups[0].display_name is not None:
            return None
        if len(groups[0].addresses) != 1:
            return None
        mailbox = groups[0].addresses[0]
        username, domain = mailbox.username, mailbox.domain
    except Exception:  # the stdlib parser raises assorted errors on hostile input
        return None
    if not username or not domain or "@" in domain or any(ch.isspace() for ch in domain):
        return None
    # The addr-spec must be ASCII: `str.lower()` on other text is Unicode case mapping (the Kelvin
    # sign becomes "k"), which would turn one address into another. An IDN arrives as punycode.
    if not (username.isascii() and domain.isascii()):
        return None
    return f"{username}@{domain}".lower()


def _domain(value: str) -> str:
    """Comparable domain of a domain or an address: lower-cased, one trailing dot removed.
    Non-ASCII text gives "" (it is never case-mapped and never equal to a From domain)."""
    domain = value.strip().rpartition("@")[2]
    if not domain.isascii():
        return ""
    domain = domain.lower()
    return domain[:-1] if domain.endswith(".") else domain


def _trusted_header(
    values: Sequence[str], authserv_id: str
) -> tuple[AuthResults | None, str | None]:
    """The topmost header of our authserv-id, or the reason there is none to trust."""
    ours = authserv_id.strip().lower()
    if not ours:
        return None, NO_TRUSTED_AUTH_RESULTS
    for value in values:  # topmost first
        parsed = parse_authentication_results(value)
        if parsed is not None:
            if parsed.authserv_id == ours:
                return parsed, None
        elif claimed_authserv_id(value) == ours:
            return None, AUTH_RESULTS_UNPARSEABLE
    return None, NO_TRUSTED_AUTH_RESULTS


def _alignment(header: AuthResults, from_domain: str) -> tuple[bool, bool]:
    spf = dkim = False
    if not from_domain:
        return spf, dkim
    for entry in header.results:
        if entry.result != "pass":
            continue
        if entry.method == "spf":
            mailfrom = entry.properties.get("smtp.mailfrom")
            spf = spf or (mailfrom is not None and _domain(mailfrom) == from_domain)
        elif entry.method == "dkim":
            signer = entry.properties.get("header.d")
            dkim = dkim or (signer is not None and _domain(signer) == from_domain)
    return spf, dkim


def verify_sender(
    *,
    from_values: Sequence[str],
    auth_results_values: Sequence[str],
    authserv_id: str,
    contact: ContactInfo | None,
    contact_lookup_failed: bool = False,
) -> SenderIdentity:
    """Apply the four rules. `from_values` / `auth_results_values` are the raw header values,
    topmost first. `contact` is what the lookup returned for `sender_address(from_values)`;
    `contact_lookup_failed` says that the lookup could not be done (reason
    `contact_lookup_unavailable` instead of `contact_not_found`)."""
    reasons: list[str] = []

    address = sender_address(from_values)
    if address is None:
        reasons.append(FROM_AMBIGUOUS)

    spf_aligned = dkim_aligned = False
    header, problem = _trusted_header(auth_results_values, authserv_id)
    if header is None:
        reasons.append(problem or NO_TRUSTED_AUTH_RESULTS)
    else:
        spf_aligned, dkim_aligned = _alignment(header, _domain(address) if address else "")
        if not (spf_aligned or dkim_aligned):
            reasons.append(AUTH_NOT_ALIGNED)

    if contact is None:
        reasons.append(CONTACT_LOOKUP_UNAVAILABLE if contact_lookup_failed else CONTACT_NOT_FOUND)
    else:
        stored = contact.email.strip()
        if address is None or not stored.isascii() or stored.lower() != address:
            reasons.append(CONTACT_MISMATCH)
        if not contact.verified:
            reasons.append(CONTACT_UNVERIFIED)

    verified = not reasons and contact is not None and address is not None
    return SenderIdentity(
        address=address or "",
        verified=verified,
        reasons=tuple(reasons),
        spf_aligned=spf_aligned,
        dkim_aligned=dkim_aligned,
        contact_id=contact.contact_id if verified and contact is not None else None,
        buyer_id=contact.buyer_id if verified and contact is not None else None,
        matched_contact_id=contact.contact_id if contact is not None else None,
        authserv_id=authserv_id.strip().lower(),
    )


__all__ = [
    "AUTH_NOT_ALIGNED",
    "AUTH_RESULTS_UNPARSEABLE",
    "CONTACT_LOOKUP_UNAVAILABLE",
    "CONTACT_MISMATCH",
    "CONTACT_NOT_FOUND",
    "CONTACT_UNVERIFIED",
    "FROM_AMBIGUOUS",
    "NO_TRUSTED_AUTH_RESULTS",
    "ContactInfo",
    "SenderIdentity",
    "sender_address",
    "verify_sender",
]
