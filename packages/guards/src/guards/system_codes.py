"""Codes of our systems that a buyer never reads (M10.2, owner order 2026-12-27).

Two fixed lists. A port code of our data is replaced by the port's name before the reply is
checked. Any other code of our enums is a finding, and the redraft says it in plain words. Pure
code: a code counts only in upper case and as a word of its own, so "shipped" is no code. A group
of characters with a digit (an order number), an "@" or a "//" is a reference and stays as it is.
Terms of trade (FOB, PI, COO) and codes that are also currencies, company names or usual
abbreviations (PLN, AIR, EXPRESS, EST, ACT, GTIN) are in neither list.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from guards.output import Finding

SYSTEM_CODE = "system_code"
PORT_NAMES: dict[str, str] = {  # `data/transform_online_retail.py`, and the two of the fixtures
    "AEJEA": "Jebel Ali", "AUSYD": "Sydney", "BEANR": "Antwerp", "BHKBS": "Khalifa Bin Salman Port",
    "CAVAN": "Vancouver", "CNNGB": "Ningbo", "CNSHA": "Shanghai", "DEHAM": "Hamburg",
    "DKAAR": "Aarhus", "ESVLC": "Valencia", "FRLEH": "Le Havre", "GBFXT": "Felixstowe",
    "HKHKG": "Hong Kong", "IEDUB": "Dublin", "ITGOA": "Genoa", "JPTYO": "Tokyo",
    "NLRTM": "Rotterdam", "PTLIS": "Lisbon", "SGSIN": "Singapore", "USLAX": "Los Angeles",
}  # fmt: skip
SYSTEM_CODES: tuple[str, ...] = (
    # `erp_gateway.status.OrderStatus`
    "PENDING_DEPOSIT", "IN_PRODUCTION", "READY_TO_SHIP", "SHIPPED", "ARRIVED", "DELIVERED",
    "CANCELLED", "ON_HOLD",
    # shipment modes and document types (`erp_gateway.seed`, `erp_gateway.models`)
    "SEA_FCL", "SEA_LCL", "BL_COPY", "TEST_REPORT",
    # tracking events (`logistics_mock.models`)
    "ARRI", "DEPA", "LOAD", "DISC", "GTOT", "STUF", "STRP", "EMPTY", "LADEN",
)  # fmt: skip

_GROUP = re.compile(r"[^\s()\[\]{}<>\"'„“”‚‘’«»,;:!?|–—]+")  # noqa: RUF001


def _any_of(codes: Iterable[str]) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)(?:" + "|".join(codes) + r")(?!\w)")


_PORT = _any_of(PORT_NAMES)
_CODE = _any_of((*SYSTEM_CODES, *PORT_NAMES))
# "Ningbo (CNNGB)", "Ningbo, CNNGB" and "CNNGB (Ningbo)" name the port once
_NAMED_TWICE = [
    (
        re.compile(
            rf"(?<!\w)(?:{name} ?\({code}\)|{code} ?\({name}\)"
            rf"|{name},? {code}(?![\w-])|{code},? {name}(?![\w-]))"
        ),
        name,
    )
    for code, name in PORT_NAMES.items()
]


def _is_reference(group: str) -> bool:
    return "@" in group or "//" in group or any(c.isdigit() for c in group)


def _in_words(text: str, change: Callable[[str], str]) -> str:
    return _GROUP.sub(lambda m: m[0] if _is_reference(m[0]) else change(m[0]), text)


def with_port_names(text: str) -> str:
    """`text` with the name of the port in the place of each port code."""
    for pattern, name in _NAMED_TWICE:
        text = pattern.sub(name, text)
    return _in_words(text, lambda group: _PORT.sub(lambda m: PORT_NAMES[m[0]], group))


def system_code_findings(text: str) -> list[Finding]:
    """One `system_code` per code in `text`. The detail names it: it is a value of our own list,
    and the redraft has to know which word to replace."""
    groups = [m[0] for m in _GROUP.finditer(text) if not _is_reference(m[0])]
    codes = dict.fromkeys(code for group in groups for code in _CODE.findall(group))
    return [
        Finding(
            SYSTEM_CODE,
            f"{code} is a code of our systems; say what it means in plain words, in the"
            " language of the reply",
        )
        for code in codes
    ]


__all__ = [
    "PORT_NAMES",
    "SYSTEM_CODE",
    "SYSTEM_CODES",
    "system_code_findings",
    "with_port_names",
]
