"""The language a reply is written in (m6-plan "Language: en/de/fr/es/it/nl/pt; anything else
gets English with an offer to continue in it. The detector must report unsupported languages").
The language of the buyer is the one of the classification; the detector is the fallback.

lingua over ALL its languages (research fact: `LanguageDetectorBuilder.from_all_languages()`),
so a Finnish mail is reported as Finnish, not as the nearest business language. Words with a
digit (order numbers, dates) are left out of the sample. Text with no language (blank, codes
only) or whose best language has a low confidence is answered in English without an offer:
English is the working language and nothing unsupported was detected.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from typing import cast

from lingua import IsoCode639_1, Language, LanguageDetector, LanguageDetectorBuilder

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


# lead ruling L9a: one sentence is judged with the same detector, only when it has enough words
# (codes such as "EUR" and words with a digit left out) and the detector finds another language
# best, at least SENTENCE_MIN_RATIO times as likely as the reply language; names, references and
# short phrases give no finding. Measured on the recordings (848 sentences), the 70 ordinary
# replies and the sentence corpus, and on 432 foreign sentences (each of the 70 in a reply of the
# six other languages): "the best language is sure" (>= 0.9) found 126 of 432, "the reply
# language below 0.05" 397, this rule 404; none of them holds a recorded sentence or one of the
# 70 (changelog, M6 gate 3, owner scope ruling).
SENTENCE_MIN_WORDS = 4
SENTENCE_MIN_RATIO = 5.0
_WORD = re.compile(r"[^\W\d_]{2,}")


def _language(code: str) -> Language:
    return Language.from_iso_code_639_1(getattr(IsoCode639_1, code.upper()))


def foreign_sentence(sentence: str, target: str) -> str | None:
    """ISO 639-1 of the language one sentence is written in when it is not `target` (the reply
    language), else None: the best language is another, `SENTENCE_MIN_RATIO` times as likely as
    `target` or more."""
    words = [
        w
        for w in sentence.split()
        if not _DIGIT.search(w) and _WORD.search(w) and not (w.isupper() and len(w) <= 4)
    ]
    if len(words) < SENTENCE_MIN_WORDS:
        return None
    sample = " ".join(words)[:_MAX_CHARS]
    values = _detector().compute_language_confidence_values(sample)
    if not values:
        return None
    best = values[0].language.iso_code_639_1.name.lower()
    if best == target:
        return None
    reply = _detector().compute_language_confidence(sample, _language(target))
    return best if values[0].value >= SENTENCE_MIN_RATIO * reply else None


def foreign_text(text: str, target: str) -> str | None:
    """The language of a whole text when it is not `target`: `detect` finds another language and
    `target` is not within `SENTENCE_MIN_RATIO` of it (an Italian reply with a line of names and
    references is no Latin text)."""
    detected = detect(text)
    if detected is None or detected == target or target not in REPLY_LANGUAGES:
        return detected if detected != target else None
    words = [w for w in text[:_MAX_CHARS].split() if not _DIGIT.search(w)]
    sample = " ".join(words)
    best = _detector().compute_language_confidence_values(sample)[0].value
    reply = _detector().compute_language_confidence(sample, _language(target))
    return detected if best >= SENTENCE_MIN_RATIO * reply else None


def classified_language(classification: object) -> str | None:
    """ISO 639-1 of the language (BCP-47) in a stored classification, None without a valid one."""
    if not isinstance(classification, Mapping):
        return None
    language = cast(Mapping[str, object], classification).get("language")
    code = language.split("-")[0].strip().lower() if isinstance(language, str) else ""
    return code if len(code) == 2 and hasattr(IsoCode639_1, code.upper()) else None


def reply_language(
    text: str, classification: object = None, *, translated_from: str | None = None
) -> ReplyLanguage:
    """The classifier's language, because lingua is unsure on a short mail with typos (`gn-20`:
    English taken for Tagalog). lingua without a valid classification, and for a mail
    that intake translated: the classifier read our English translation of it and answers "en".
    What intake found (`translated_from`) counts only when lingua cannot decide: it knows ten
    languages and takes Finnish for Swedish."""
    if translated_from is None:
        detected = classified_language(classification) or detect(text)
    else:
        detected = detect(text) or translated_from
    if detected is not None and detected in REPLY_LANGUAGES:
        return ReplyLanguage(code=detected, detected=detected, offer_english=False)
    return ReplyLanguage(code=FALLBACK, detected=detected, offer_english=detected is not None)


__all__ = [
    "FALLBACK",
    "REPLY_LANGUAGES",
    "SENTENCE_MIN_RATIO",
    "SENTENCE_MIN_WORDS",
    "ReplyLanguage",
    "classified_language",
    "detect",
    "foreign_sentence",
    "foreign_text",
    "reply_language",
]
