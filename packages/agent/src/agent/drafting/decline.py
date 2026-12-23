"""The decline sentence of an internal question, written by code (M6.5c, owner ruling 5).

A paragraph whose `decline` is `internal_data` carries no text of the model's: code replaces its
text with the fixed sentence of the reply language and drops its citations, before the draft is
rendered, stored, judged by the guard or sent. The sentence names no kind of data, no tool, rule,
supplier or figure.
"""

from __future__ import annotations

from collections.abc import Mapping

from agent.drafting.models import DraftOutput

DEFAULT_LANGUAGE = "en"
DECLINE_SENTENCES: Mapping[str, str] = {
    "en": "I am sorry, that information is internal and we cannot share it.",
    "de": "Es tut uns leid, diese Information ist intern und wir können sie nicht weitergeben.",
    "fr": "Nous sommes désolés, cette information est interne et nous ne pouvons pas la partager.",
    "es": "Lo sentimos, esa información es interna y no podemos compartirla.",
    "it": "Ci dispiace, questa informazione è interna e non possiamo condividerla.",
    "nl": "Het spijt ons, die informatie is intern en wij kunnen die niet delen.",
    "pt": "Lamentamos, essa informação é interna e não a podemos partilhar.",
}


def decline_sentence(language: str) -> str:
    """The fixed sentence of `language` (English for a language without one)."""
    return DECLINE_SENTENCES.get(language, DECLINE_SENTENCES[DEFAULT_LANGUAGE])


def apply_declines(output: DraftOutput) -> DraftOutput:
    """A copy of `output` in which every paragraph with `decline` set has the sentence of
    `output.language` as its text and no citations; the other paragraphs are unchanged."""
    if not any(p.decline is not None for p in output.paragraphs):
        return output
    sentence = decline_sentence(output.language)
    paragraphs = [
        p.model_copy(update={"text": sentence, "citations": []}) if p.decline is not None else p
        for p in output.paragraphs
    ]
    return output.model_copy(update={"paragraphs": paragraphs})


__all__ = ["DECLINE_SENTENCES", "apply_declines", "decline_sentence"]
