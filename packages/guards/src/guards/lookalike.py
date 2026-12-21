"""Look-alike sender domains (plan §8; m6-plan M6.2a and "Owner clarifications to M6.2a" 1).

The sender's registrable domain (the last two labels: no public-suffix list is shipped) is
flagged when it is NOT a known contact domain of any buyer and NOT ours (an exact known domain,
in any case and with or without a trailing dot, is never flagged, nor is a subdomain of one),
and one rule holds against a known or own domain, checked in this order:

1. `skeleton`: the TR39 skeleton of the sender's main label (an `xn--` label decoded with
   `idna.decode` first) equals the skeleton of a known main label, while the labels differ: a
   homoglyph ("nordhavn" written with a Cyrillic o);
2. `token` (owner clarification 1): the main label contains a known main label as a whole token
   between separators (`-`, `_`, `.`) or as a prefix followed by a separator: nordhavn-interiors,
   nordhavn.co-example, harborline-payments; a label that merely shares a substring is not;
3. `edit_distance`: the main label is within Levenshtein distance 2 of a known main label of at
   least `MIN_EDIT_LABEL` characters (shorter labels would match unrelated names);
4. `punycode`: any label starts with `xn--` (also when it does not decode: fail closed).

The skeleton follows UTS #39 §4: NFD, each character mapped by the Unicode confusables table,
NFD again. The table is vendored (`CONFUSABLES_PATH`, Unicode 18.0.0, 2026-08-06) and its sha256
is pinned (`CONFUSABLES_SHA256`); a file that does not match its pin is refused. Pure code: the
one file read is the vendored table, no network.
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import idna

CONFUSABLES_PATH = Path(__file__).resolve().parent / "data" / "confusables.txt"
CONFUSABLES_SHA256 = "6ed3ee967c9dfdf6677d563c9985182fbc50a2efb7d6059cd57b2e2ce18f5b92"
MAX_EDIT_DISTANCE = 2
MIN_EDIT_LABEL = 5
SEPARATORS = ("-", "_", ".")

RULE_SKELETON = "skeleton"
RULE_TOKEN = "token"  # noqa: S105 (a rule id, not a secret)
RULE_EDIT_DISTANCE = "edit_distance"
RULE_PUNYCODE = "punycode"


@dataclass(frozen=True)
class LookalikeFinding:
    flagged: bool
    rule: str | None = None
    against: str | None = None  # the known (or own) registrable domain it imitates


@cache
def _table() -> dict[str, str]:
    raw = CONFUSABLES_PATH.read_bytes()
    if hashlib.sha256(raw).hexdigest() != CONFUSABLES_SHA256:
        raise RuntimeError("guards/data/confusables.txt does not match its pinned sha256")
    table: dict[str, str] = {}
    for line in raw.decode("utf-8-sig").splitlines():
        data = line.split("#", 1)[0].strip()
        if not data:
            continue
        fields = [f.strip() for f in data.split(";")]
        if len(fields) < 2 or not fields[0] or " " in fields[0]:
            continue
        source = chr(int(fields[0], 16))
        table[source] = "".join(chr(int(cp, 16)) for cp in fields[1].split())
    return table


def skeleton(text: str) -> str:
    """The UTS #39 skeleton: NFD, the confusables mapping per character, NFD."""
    table = _table()
    mapped = "".join(table.get(ch, ch) for ch in unicodedata.normalize("NFD", text))
    return unicodedata.normalize("NFD", mapped)


def _clean(domain: str) -> str:
    domain = domain.strip().lower()
    return domain[:-1] if domain.endswith(".") else domain


def registrable(domain: str) -> str:
    """The last two labels of `domain`, lower-cased, without a trailing dot."""
    return ".".join(_clean(domain).split(".")[-2:])


def _decode_label(label: str) -> str | None:
    """A label as Unicode: an `xn--` label decoded (None when it does not decode)."""
    if not label.startswith("xn--"):
        return label
    try:
        return idna.decode(label)
    except Exception:  # idna raises IDNAError and UnicodeError subclasses on bad A-labels
        return None


def _main_label(domain: str) -> str:
    """The label left of the top-level label (the whole name for a one-label domain)."""
    labels = registrable(domain).split(".")
    return labels[0] if len(labels) > 1 else ""


def _tokens(label: str) -> list[str]:
    out = [label]
    for sep in SEPARATORS:
        out = [part for piece in out for part in piece.split(sep)]
    return out


def levenshtein(a: str, b: str, bound: int = MAX_EDIT_DISTANCE) -> int:
    """Edit distance of `a` and `b`; any value above `bound` is returned as `bound + 1`."""
    if abs(len(a) - len(b)) > bound:
        return bound + 1
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        for j, cb in enumerate(b, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        if min(current) > bound:
            return bound + 1
        previous = current
    return min(previous[-1], bound + 1)


def _known_labels(domains: Iterable[str]) -> list[tuple[str, str]]:
    """(registrable domain, decoded main label) of each known domain, sorted, each once."""
    found: dict[str, str] = {}
    for domain in domains:
        reg = registrable(domain)
        label = _decode_label(_main_label(domain))
        if reg and label:
            found[reg] = label
    return sorted(found.items())


def check_lookalike(
    sender_domain: str, *, known_domains: Iterable[str], own_domains: Iterable[str]
) -> LookalikeFinding:
    """See the module doc. Never raises on any sender domain."""
    reg = registrable(sender_domain)
    known = _known_labels([*known_domains, *own_domains])
    if not reg or reg in {k for k, _ in known}:
        return LookalikeFinding(flagged=False)
    labels = reg.split(".")
    punycode = any(label.startswith("xn--") for label in labels)
    main = _decode_label(labels[0]) if len(labels) > 1 else None
    if main:
        shape = skeleton(main)
        for domain, label in known:
            if label != main and skeleton(label) == shape:
                return LookalikeFinding(flagged=True, rule=RULE_SKELETON, against=domain)
        tokens = _tokens(main)
        for domain, label in known:
            if label in tokens:  # a whole token; the first one is the prefix case
                return LookalikeFinding(flagged=True, rule=RULE_TOKEN, against=domain)
        for domain, label in known:
            if len(label) >= MIN_EDIT_LABEL and levenshtein(main, label) <= MAX_EDIT_DISTANCE:
                return LookalikeFinding(flagged=True, rule=RULE_EDIT_DISTANCE, against=domain)
    if punycode:
        return LookalikeFinding(flagged=True, rule=RULE_PUNYCODE)
    return LookalikeFinding(flagged=False)


__all__ = [
    "CONFUSABLES_PATH",
    "CONFUSABLES_SHA256",
    "RULE_EDIT_DISTANCE",
    "RULE_PUNYCODE",
    "RULE_SKELETON",
    "RULE_TOKEN",
    "LookalikeFinding",
    "check_lookalike",
    "levenshtein",
    "registrable",
    "skeleton",
]
