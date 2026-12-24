"""The reply as code renders it from the model's paragraphs (m6-plan "Code renders the subject
`[HL-#n]` and the signature (AI disclosure plus the "HUMAN" route)").

- subject: `[<ticket ref>] Re: <original subject>` on one line (line breaks and control
  characters of the original become blanks);
- body: the paragraphs' texts in order, each once; for the English fallback of an unsupported
  language an offer, written by code, to go on in English; then the signature in the reply's
  language: the reply was written by an AI assistant, and a reply with the word HUMAN reaches a
  person. The model writes neither the subject nor the signature.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from agent.drafting.models import DraftOutput

_CONTROL = re.compile(r"[\x00-\x1f\x7f\u0085\u2028\u2029]+")
_REPLY_PREFIX = re.compile(r"^\s*(re|aw|sv|antw|r)\s*:\s*", re.IGNORECASE)
MAX_SUBJECT_CHARS = 200

SIGNATURES: dict[str, str] = {
    "en": (
        "This reply was written by Harborline's AI assistant. To reach a person, reply with"
        " the word HUMAN.\nHarborline Customer Support"
    ),
    "de": (
        "Diese Antwort wurde vom AI-Assistenten (KI) von Harborline verfasst. Wenn Sie mit einem"
        " Menschen sprechen möchten, antworten Sie mit dem Wort HUMAN.\nHarborline Kundendienst"
    ),
    "fr": (
        "Cette réponse a été rédigée par l'assistant AI (IA) de Harborline. Pour parler à une"
        " personne, répondez avec le mot HUMAN.\nService client Harborline"
    ),
    "es": (
        "Esta respuesta fue redactada por el asistente AI (IA) de Harborline. Para hablar con una"
        " persona, responda con la palabra HUMAN.\nAtención al cliente de Harborline"
    ),
    "it": (
        "Questa risposta è stata scritta dall'assistente AI (IA) di Harborline. Per parlare con"
        " una persona, rispondete con la parola HUMAN.\nServizio clienti Harborline"
    ),
    "nl": (
        "Dit antwoord is geschreven door de AI-assistent van Harborline. Wilt u een medewerker"
        " spreken, antwoord dan met het woord HUMAN.\nKlantenservice Harborline"
    ),
    "pt": (
        "Esta resposta foi escrita pelo assistente AI (IA) da Harborline. Para falar com uma"
        " pessoa, responda com a palavra HUMAN.\nApoio ao cliente Harborline"
    ),
}
# M8.0b (owner decision 2026-12-23): under a person's reply that began as an AI draft
AI_HELPED: dict[str, str] = {
    "en": "Written with the help of AI and checked by a person.",
    "de": "Mit Hilfe von KI verfasst und von einem Menschen geprüft.",
    "fr": "Rédigé avec l'aide de l'IA et vérifié par une personne.",
    "es": "Redactado con ayuda de IA y revisado por una persona.",
    "it": "Scritto con l'aiuto dell'IA e controllato da una persona.",
    "nl": "Geschreven met hulp van AI en gecontroleerd door een mens.",
    "pt": "Escrito com a ajuda de IA e verificado por uma pessoa.",
}
ENGLISH_OFFER = (
    "We are not able to write in your language yet, so this reply is in English. We are glad"
    " to go on in English; just reply to this email."
)


@dataclass(frozen=True)
class RenderedReply:
    subject: str
    body_text: str


def render_subject(ticket_ref: str, original_subject: str) -> str:
    clean = " ".join(_CONTROL.sub(" ", original_subject).split())
    while True:  # one "Re:" of ours, not a chain of them
        stripped = _REPLY_PREFIX.sub("", clean, count=1)
        if stripped == clean:
            break
        clean = stripped
    clean = clean.replace(f"[{ticket_ref}]", "").strip()[:MAX_SUBJECT_CHARS]
    return f"[{ticket_ref}] Re: {clean}" if clean else f"[{ticket_ref}] Re: your message"


def render_reply(
    output: DraftOutput, *, ticket_ref: str, original_subject: str, offer_english: bool = False
) -> RenderedReply:
    parts = [p.text.strip() for p in output.paragraphs]
    if offer_english:
        parts.append(ENGLISH_OFFER)
    signature = SIGNATURES.get(output.language, SIGNATURES["en"])
    body = "\n\n".join([*(p for p in parts if p), f"--\n{signature}"])
    return RenderedReply(subject=render_subject(ticket_ref, original_subject), body_text=body)


def split_signature(body: str) -> tuple[str, str | None]:
    """(the text, the signature code put under it), None when it has none of ours."""
    text, mark, signature = body.rstrip().rpartition("--\n")
    known = {
        *SIGNATURES.values(),
        *map(person_signature, SIGNATURES),
        *map(assisted_signature, SIGNATURES),
    }
    if not mark or signature not in known:
        return body, None
    return text.rstrip(), signature


def with_signature(text: str, signature: str | None) -> str:
    return text if signature is None else f"{text.rstrip()}\n\n--\n{signature}"


def person_signature(language: str) -> str:
    """Under a reply that a person wrote (M7b.3): our name in the reply's language, without the
    sentence about the AI assistant."""
    return SIGNATURES.get(language, SIGNATURES["en"]).rpartition("\n")[2]


def assisted_signature(language: str) -> str:
    """Under a person's reply for which a draft was put into the field (M8.0b)."""
    helped = AI_HELPED.get(language, AI_HELPED["en"])
    return f"{helped}\n{person_signature(language)}"


__all__ = [
    "AI_HELPED",
    "ENGLISH_OFFER",
    "SIGNATURES",
    "RenderedReply",
    "assisted_signature",
    "person_signature",
    "render_reply",
    "render_subject",
    "split_signature",
    "with_signature",
]
