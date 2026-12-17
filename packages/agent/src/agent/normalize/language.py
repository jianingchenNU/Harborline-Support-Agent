"""Language ID (FR-INT-07) with lingua, limited to the languages the business handles.

Returns ISO 639-1 codes. Blank, numeric or undecidable text is "en": a wrong non-English guess
would cost a translation call, and English is the working language.
"""

from __future__ import annotations

from functools import cache

from lingua import IsoCode639_1, LanguageDetector, LanguageDetectorBuilder

SUPPORTED_LANGUAGES: tuple[str, ...] = ("en", "de", "fr", "es", "it", "nl", "pt", "da", "sv", "zh")
DEFAULT_LANGUAGE = "en"
# Below this confidence of the best candidate the text is treated as undecidable ("Hello,\n\nA
# question." scores about 0.3 for Italian; whole sentences score above 0.9).
MIN_CONFIDENCE = 0.5
_MAX_CHARS = 5_000  # enough to decide; bounds the work on very long bodies


@cache
def _detector() -> LanguageDetector:
    codes: list[IsoCode639_1] = [getattr(IsoCode639_1, c.upper()) for c in SUPPORTED_LANGUAGES]
    return LanguageDetectorBuilder.from_iso_codes_639_1(*codes).build()


def detect_language(text: str) -> str:
    sample = text.strip()[:_MAX_CHARS]
    if not sample:
        return DEFAULT_LANGUAGE
    values = _detector().compute_language_confidence_values(sample)
    if not values or values[0].value < MIN_CONFIDENCE:
        return DEFAULT_LANGUAGE
    return values[0].language.iso_code_639_1.name.lower()


__all__ = ["DEFAULT_LANGUAGE", "MIN_CONFIDENCE", "SUPPORTED_LANGUAGES", "detect_language"]
