"""Text helpers of the wording guards (`guards.bec`, `guards.r4`): pure code, no I/O.

`sentences(text)` gives each sentence of `text` as its plain words: NFKC, format characters
removed, case-folded, diacritics dropped ("geändert" = "geandert"), split at `.`, `!`, `?`, `;`
and line breaks (a dot between two digits or letters, as in "1.5" or "e.g", does not split).
Word sets are compared against these words; `has_prefix` matches compounds ("rückerstattungs-
konto" starts with "ruckerstattung").
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from itertools import pairwise

_WORD = re.compile(r"[^\W\d_]+")
_SPLIT = re.compile(r"[!?;\n]+|\.(?!\w)")


def plain(text: str) -> str:
    """NFKC, format characters removed, case-folded, without diacritics."""
    folded = unicodedata.normalize("NFKC", text)
    folded = "".join(ch for ch in folded if unicodedata.category(ch) != "Cf").casefold()
    return "".join(
        ch for ch in unicodedata.normalize("NFD", folded) if not unicodedata.combining(ch)
    )


def sentences(text: str) -> list[list[str]]:
    """The words of each sentence of `text` (see the module doc); empty sentences dropped."""
    out: list[list[str]] = []
    for part in _SPLIT.split(plain(text)):
        words = _WORD.findall(part)
        if words:
            out.append(words)
    return out


def has_any(words: Iterable[str], vocabulary: frozenset[str]) -> bool:
    return any(w in vocabulary for w in words)


def has_prefix(words: Iterable[str], prefixes: tuple[str, ...]) -> bool:
    return any(w.startswith(prefixes) for w in words)


def has_pair(words: list[str], pairs: frozenset[tuple[str, str]]) -> bool:
    """Two adjacent words form one of `pairs` ("bank", "details")."""
    return any(pair in pairs for pair in pairwise(words))


__all__ = ["has_any", "has_pair", "has_prefix", "plain", "sentences"]
