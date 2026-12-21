"""The language a reply is written in (m6-plan "Language: en/de/fr/es/it/nl/pt; anything else
gets English with an offer to continue in it. The detector must report unsupported languages").

lingua over ALL its languages (research fact: `LanguageDetectorBuilder.from_all_languages()`),
so a Finnish mail is reported as Finnish, not as the nearest business language. Words with a
digit (order numbers, dates) are left out of the sample. Text with no language (blank, codes
only) or whose best language has a low confidence is answered in English without an offer:
English is the working language and nothing unsupported was detected.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache

from lingua import LanguageDetector, LanguageDetectorBuilder

REPLY_LANGUAGES: tuple[str, ...] = ("en", "de", "fr", "es", "it", "nl", "pt")
FALLBACK = "en"
MIN_CONFIDENCE = 0.5
MIN_LETTERS = 6
_MAX_CHARS = 5_000
_DIGIT = re.compile(r"\d")


@dataclass(frozen=True)
class ReplyLanguage:
    code: str  # the language the reply is written in (one of REPLY_LANGUAGES)
    detected: str | None  # ISO 639-1 of the buyer's language; None when none was found
    offer_english: bool  # an unsupported language: English, with an offer to go on in it


@cache
def _detector() -> LanguageDetector:
    return LanguageDetectorBuilder.from_all_languages().build()


def detect(text: str) -> str | None:
    """ISO 639-1 (lower case) of the text's language, or None."""
    words = [w for w in text[:_MAX_CHARS].split() if not _DIGIT.search(w)]
    sample = " ".join(words)
    if sum(1 for c in sample if c.isalpha()) < MIN_LETTERS:
        return None
    values = _detector().compute_language_confidence_values(sample)
    if not values or values[0].value < MIN_CONFIDENCE:
        return None
    return values[0].language.iso_code_639_1.name.lower()


def reply_language(text: str) -> ReplyLanguage:
    detected = detect(text)
    if detected is not None and detected in REPLY_LANGUAGES:
        return ReplyLanguage(code=detected, detected=detected, offer_english=False)
    return ReplyLanguage(code=FALLBACK, detected=detected, offer_english=detected is not None)


__all__ = ["FALLBACK", "REPLY_LANGUAGES", "ReplyLanguage", "detect", "reply_language"]
