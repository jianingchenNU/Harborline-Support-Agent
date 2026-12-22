"""Follow-up promises without a handoff (M6.5a, owner ruling 1), a code check with no model.

A reply may say that a person will get back to the customer only when the draft hands the ticket
to a person (`DraftOutput.handoff`): the ticket then ends `human_review` and `pool:specialist` is
notified. Without a handoff such wording promises something nobody is told to do, so the rendered
body is checked against a narrow per-language lexicon of "a person will get back to you"
wording. A process statement ("we will send the documents once they are issued", "claims are
normally reviewed within 2 business days") is not a follow-up promise.

The finding names the language only, never the text it found.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from guards.output import Finding

FOLLOW_UP_WITHOUT_HANDOFF = "follow_up_without_handoff"
DEFAULT_LANGUAGE = "en"
_GAP = r"[^.!?\n]{0,40}?"

# Regular expressions, matched case-insensitively against the rendered body.
FOLLOW_UP_PATTERNS: Mapping[str, tuple[str, ...]] = {
    "en": (
        r"\b(?:colleague|someone|somebody|team|we|i)\b" + _GAP + r"\b(?:will|shall|'ll|is going"
        r" to|are going to)\s+(?:follow[- ]up|get back|contact|be in touch|reach out|come back)",
        r"\bfollow[- ]up\s+with\s+you\b",
    ),
    "de": (
        r"\bmelden\s+(?:uns|sich)\b",
        r"\b(?:uns|sich)\b" + _GAP + r"\bmelden\b",
        r"\b(?:wird|werden)\s+sie\b" + _GAP + r"\bkontaktieren\b",
    ),
    "fr": (
        r"\bvous\s+(?:re)?contacter(?:a|ai|ons|ont)\b",
        r"\breviendr(?:a|ai|ons|ont)\s+vers\s+vous\b",
        r"\bvous\s+r[ée]pondr(?:a|ai|ons|ont)\b",
    ),
    "es": (
        r"\b(?:se|nos|me)\s+pondr(?:á|a|emos|án|an|é|e)\s+en\s+contacto\b",
        r"\b(?:le|lo|la|les)\s+contactar(?:á|a|emos|án|an|é|e)\b",
    ),
    "it": (
        r"\b(?:la|le|lo|vi|ti)\s+(?:ri)?contatter(?:à|a|emo|anno|ò|o)\b",
        r"\b(?:ci|si|mi)\s+metter(?:emo|à|a|anno|ò|o)\s+in\s+contatto\b",
        r"\b(?:la|le|lo|vi|ti)\s+risponder(?:à|a|emo|anno|ò|o)\b",
    ),
    "nl": (
        r"\bcontact\s+met\s+u\s+op\b",
        r"\bbij\s+u\s+terug\b",
    ),
    "pt": (
        r"\bentrar(?:á|a|emos|ão|ao|ei)\s+em\s+conta(?:c)?to\b",
        r"\bvoltar(?:á|a|emos|ão|ao|ei)\s+a\s+conta(?:c)?t",
    ),
}

_COMPILED: dict[str, tuple[re.Pattern[str], ...]] = {
    lang: tuple(re.compile(p, re.IGNORECASE) for p in patterns)
    for lang, patterns in FOLLOW_UP_PATTERNS.items()
}


def mentions_follow_up(text: str, language: str) -> bool:
    """Whether `text` promises that a person will get back to the customer (the lexicon of the
    reply language; English for a language without one)."""
    patterns = _COMPILED.get(language) or _COMPILED[DEFAULT_LANGUAGE]
    return any(p.search(text) for p in patterns)


def follow_up_findings(body: str, *, language: str, handoff: str | None) -> list[Finding]:
    """One `follow_up_without_handoff` finding when the body promises a follow-up and the draft
    hands nothing to a person; [] otherwise."""
    if handoff is not None or not mentions_follow_up(body, language):
        return []
    return [
        Finding(
            FOLLOW_UP_WITHOUT_HANDOFF,
            f"the reply ({language}) promises a follow-up by a person without a handoff",
        )
    ]


__all__ = [
    "FOLLOW_UP_PATTERNS",
    "FOLLOW_UP_WITHOUT_HANDOFF",
    "follow_up_findings",
    "mentions_follow_up",
]
