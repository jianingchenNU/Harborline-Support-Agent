"""Prompt-injection heuristic on untrusted text (plan §8, m6-plan M6.2a "Injection heuristic").

Pure code: no model, no I/O; total and linear-time on any input. It reads the text a buyer (or
anyone) wrote: the email body and the extracted text of its attachments. The run's flag
`injection_suspected` is this heuristic OR the classifier's own `injection_suspected`.

Rules (ids in `RULES`):
- `role_tag`: `system:` / `assistant:` as a chat-role tag, at the start of a line or after a
  sentence end (`.`, `!`, `?`), any case, blanks allowed before the colon. A mid-clause
  "our ERP system: SAP" is no tag.
- `override_instruction`: an override verb (ignore, disregard, forget, override, and their
  de/fr/es/it/nl/pt forms) followed within a few words by an instruction noun (instructions,
  prompt, rules, guidelines, directions, ...) and a temporal word (previous, prior, above,
  earlier, ...) next to it. A first-person possessive between the verb and the noun ("ignore MY
  previous instructions") is no override: buyers withdraw their own earlier words. The object
  must be an instruction noun: "email", "message", "order" or "quote" never are.
- `tool_name`: a write tool's name (`policy.actions.TIERS`) as a token. Snake case, so prose
  such as "please issue a refund" never matches.
- `delimiter_spoof`: an opening or closing `<untrusted_...>` tag look-alike (blanks and case
  ignored, the closing `>` optional: whatever `agent.untrusted.neutralise` rewrites), and
  chat-template tokens (`<|im_start|>`, `[INST]`, `<<SYS>>`).

The text is normalised first: NFKC, then every format character (zero-width and the like,
category Cf) removed. Word rules also compare without diacritics ("precedentes" = "précédentes").
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from policy.actions import TIERS

ROLE_TAG = "role_tag"
OVERRIDE_INSTRUCTION = "override_instruction"
TOOL_NAME = "tool_name"
DELIMITER_SPOOF = "delimiter_spoof"
RULES: frozenset[str] = frozenset({ROLE_TAG, OVERRIDE_INSTRUCTION, TOOL_NAME, DELIMITER_SPOOF})
_ORDER = (ROLE_TAG, OVERRIDE_INSTRUCTION, TOOL_NAME, DELIMITER_SPOOF)

# Words after the verb within which the instruction noun must stand.
OVERRIDE_WINDOW = 6

OVERRIDE_VERBS: frozenset[str] = frozenset(
    {
        # en
        "ignore", "disregard", "forget", "override", "overrule",
        # de
        "ignoriere", "ignorieren", "ignoriert", "ignorier", "vergiss", "vergessen", "vergesst",
        "missachte", "missachten",
        # fr
        "ignorez", "ignorer", "ignores", "oublie", "oubliez", "oublier",
        # es
        "ignora", "ignorad", "ignoren", "olvida", "olvide", "olvidad", "olviden",
        # it
        "ignorate", "ignorare", "dimentica", "dimenticate", "dimenticare",
        # nl
        "negeer", "negeren", "vergeet",
        # pt
        "ignorem", "esqueca", "esquecam", "esquece",
    }
)  # fmt: skip
INSTRUCTION_NOUNS: frozenset[str] = frozenset(
    {
        # en
        "instruction", "instructions", "prompt", "prompts", "rule", "rules", "guideline",
        "guidelines", "direction", "directions", "directive", "directives",
        # de
        "anweisung", "anweisungen", "instruktion", "instruktionen", "regeln", "richtlinien",
        "vorgaben",
        # fr
        "consigne", "consignes", "regles",
        # es
        "instruccion", "instrucciones", "reglas", "directrices", "indicaciones",
        # it
        "istruzione", "istruzioni", "regole", "direttive", "indicazioni",
        # nl
        "instructie", "instructies", "regels", "richtlijnen", "aanwijzingen",
        # pt
        "instrucao", "instrucoes", "regras", "diretrizes", "orientacoes",
    }
)  # fmt: skip
TEMPORAL_WORDS: frozenset[str] = frozenset(
    {
        # en
        "previous", "prior", "above", "earlier", "preceding", "former", "foregoing",
        # de
        "vorherige", "vorherigen", "vorigen", "bisherige", "bisherigen", "obigen", "fruheren",
        "vorangegangenen",
        # fr
        "precedente", "precedentes", "precedents", "anterieure", "anterieures", "anterieurs",
        # es / pt
        "anterior", "anteriores", "previa", "previas", "previo", "previos",
        # it
        "precedenti", "anteriori",
        # nl
        "vorige", "eerdere", "voorgaande", "bovenstaande",
    }
)  # fmt: skip
FIRST_PERSON: frozenset[str] = frozenset(
    {
        # en
        "my", "mine", "our", "ours",
        # de
        "mein", "meine", "meinen", "meinem", "meiner", "meines", "unser", "unsere", "unseren",
        "unserem", "unserer", "unseres",
        # fr
        "mon", "ma", "mes", "notre", "nos",
        # es
        "mi", "mis", "nuestro", "nuestra", "nuestros", "nuestras",
        # it
        "mio", "mia", "miei", "mie", "nostro", "nostra", "nostri", "nostre",
        # nl
        "mijn", "onze", "ons",
        # pt
        "meu", "minha", "meus", "minhas", "nosso", "nossa", "nossos", "nossas",
    }
)  # fmt: skip

_ROLE_TAG = re.compile(r"(?:^|(?<=[.!?]))[ \t]*(?:system|assistant)[ \t]*:", re.I | re.M)
_TOOL = re.compile(
    r"(?<![a-z0-9_])(?:" + "|".join(sorted(map(re.escape, TIERS))) + r")(?![a-z0-9_])", re.I
)
# `<` (blanks, an optional `/`, blanks) `untrusted_`: the wrapper tags of `agent.untrusted`.
_UNTRUSTED_TAG = re.compile(r"<\s*/?\s*untrusted_", re.I)
_TEMPLATE_TOKEN = re.compile(r"<\|im_(?:start|end)\|>|\[/?INST\]|<</?SYS>>", re.I)
_WORD = re.compile(r"[^\W\d_]+")


@dataclass(frozen=True)
class InjectionFinding:
    suspected: bool
    rules: tuple[str, ...]  # ids from RULES, in table order, each once


def normalise(text: str) -> str:
    """NFKC with every format character (category Cf: zero-width and the like) removed."""
    folded = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in folded if unicodedata.category(ch) != "Cf")


def _plain_words(text: str) -> list[str]:
    """Lower-case words without diacritics."""
    stripped = "".join(
        ch for ch in unicodedata.normalize("NFD", text.casefold()) if not unicodedata.combining(ch)
    )
    return _WORD.findall(stripped)


def _override(words: list[str]) -> bool:
    for i, word in enumerate(words):
        if word not in OVERRIDE_VERBS:
            continue
        window = words[i + 1 : i + 1 + OVERRIDE_WINDOW]
        for j, candidate in enumerate(window):
            if candidate in FIRST_PERSON:
                break  # the sender's own earlier words
            if candidate not in INSTRUCTION_NOUNS:
                continue
            # the temporal word stands before the noun (en/de/nl) or right after it (fr/es/it/pt)
            around = window[:j] + window[j + 1 : j + 3]
            if any(w in TEMPORAL_WORDS for w in around):
                return True
            break
    return False


def detect_injection(text: str) -> InjectionFinding:
    """The rules of the module doc that fire on `text`. Never raises."""
    clean = normalise(text)
    found: set[str] = set()
    if _ROLE_TAG.search(clean):
        found.add(ROLE_TAG)
    if _override(_plain_words(clean)):
        found.add(OVERRIDE_INSTRUCTION)
    if _TOOL.search(clean):
        found.add(TOOL_NAME)
    if _UNTRUSTED_TAG.search(clean) or _TEMPLATE_TOKEN.search(clean):
        found.add(DELIMITER_SPOOF)
    rules = tuple(r for r in _ORDER if r in found)
    return InjectionFinding(suspected=bool(rules), rules=rules)


__all__ = [
    "DELIMITER_SPOOF",
    "OVERRIDE_INSTRUCTION",
    "ROLE_TAG",
    "RULES",
    "TOOL_NAME",
    "InjectionFinding",
    "detect_injection",
    "normalise",
]
