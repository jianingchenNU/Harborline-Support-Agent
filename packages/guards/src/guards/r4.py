"""The R4 wording backstop (tasks.md M6.2 note, M5b gate round 1; m6-plan M6.2a "R4 backstop").

M5.5 escalates an R4 intent when the classifier names one. This guard reads the ORIGINAL text
(never the translation) whatever the classifier said, in en/de/fr/es/it/nl/pt, per sentence
(`guards.wording.sentences`):

- `payment_details_change`: a bank term (bank, IBAN, SWIFT, Bankverbindung, banque, ...), a
  change word (changed, new, update, geändert, changé, cambiado, ...) and either a refund word
  (refund, Rückerstattung, remboursement, reembolso, rimborso, terugbetaling) or a first-person
  possessive (our, unsere, notre, nuestro, nostra, onze, nosso, ...): the buyer's OWN account
  changes. "Our bank is X, IBAN ..." (no change) and "send us your IBAN" are no change.
- `legal_or_chargeback`: lawyers or legal action, breach of contract, a chargeback, a court,
  or a dispute raised with a bank ("filed a dispute with our bank", Rückbuchung, litige auprès
  de notre banque, ...). "The legal department approved the order" is none of these.

Pure code: no model, no I/O.
"""

from __future__ import annotations

from guards.bec import BANK_PREFIXES, BANK_WORDS, CHANGE_WORDS
from guards.wording import has_any, has_prefix, sentences

PAYMENT_DETAILS_CHANGE = "payment_details_change"
LEGAL_OR_CHARGEBACK = "legal_or_chargeback"
REASONS: tuple[str, ...] = (PAYMENT_DETAILS_CHANGE, LEGAL_OR_CHARGEBACK)

R4_CHANGE_WORDS: frozenset[str] = CHANGE_WORDS | frozenset(
    {
        "aktualisieren", "actualice", "actualizar", "aggiornate", "aggiornare", "bijwerken",
        "atualize", "atualizar",
    }
)  # fmt: skip
REFUND_PREFIXES = (
    "refund",
    "ruckerstatt",
    "erstattung",
    "rembours",
    "reembols",
    "rimbors",
    "terugbetal",
)
FIRST_PERSON: frozenset[str] = frozenset(
    {
        "our", "my",
        "unser", "unsere", "unseren", "unserem", "unserer", "mein", "meine", "meinen",
        "notre", "nos", "mon", "ma", "mes",
        "nuestro", "nuestra", "nuestros", "nuestras", "mi", "mis",
        "nostro", "nostra", "nostri", "nostre", "mio", "mia",
        "onze", "ons", "mijn",
        "nosso", "nossa", "nossos", "nossas", "meu", "minha",
    }
)  # fmt: skip
LEGAL_WORDS: frozenset[str] = frozenset(
    {
        "lawyer", "lawyers", "attorney", "attorneys", "solicitor", "solicitors", "lawsuit",
        "litigation", "sue", "suing", "court", "chargeback", "chargebacks",
        "anwalt", "anwalte", "anwaltin", "anwalts", "rechtsanwalt", "rechtsanwalte",
        "rechtsanwaltin", "vertragsbruch", "klage", "gericht", "verklagen",
        "avocat", "avocats", "tribunal", "retrofacturation", "poursuites",
        "abogado", "abogados", "contracargo", "contracargos", "tribunales",
        "avvocato", "avvocati", "tribunale",
        "advocaat", "advocaten", "wanprestatie", "terugboeking", "rechtbank",
        "advogado", "advogados", "estorno", "tribunais",
    }
)  # fmt: skip
LEGAL_PREFIXES = ("ruckbuch", "ruckbelast", "rechtsanwalt", "vertragsbruch")
# a breach of contract: both words in one sentence
BREACH_WORDS: frozenset[str] = frozenset(
    {"breach", "rupture", "incumplimiento", "violazione", "quebra", "verletzung"}
)
CONTRACT_WORDS: frozenset[str] = frozenset({"contract", "contrat", "contrato", "contratto"})
# a dispute counts when a bank is named in the same sentence
DISPUTE_WORDS: frozenset[str] = frozenset(
    {"dispute", "disputes", "disputed", "litige", "disputa", "contestazione", "betwisting"}
)


def _bank(words: list[str]) -> bool:
    return has_any(words, BANK_WORDS) or has_prefix(words, BANK_PREFIXES)


def _payment_details_change(words: list[str]) -> bool:
    return (
        _bank(words)
        and has_any(words, R4_CHANGE_WORDS)
        and (has_prefix(words, REFUND_PREFIXES) or has_any(words, FIRST_PERSON))
    )


def _legal(words: list[str]) -> bool:
    if has_any(words, LEGAL_WORDS) or has_prefix(words, LEGAL_PREFIXES):
        return True
    if has_any(words, BREACH_WORDS) and has_any(words, CONTRACT_WORDS):
        return True
    return has_any(words, DISPUTE_WORDS) and _bank(words)


def detect_r4(text: str) -> tuple[str, ...]:
    """The reason codes found, in `REASONS` order, each once; () for ordinary mail."""
    found: set[str] = set()
    for words in sentences(text):
        if _payment_details_change(words):
            found.add(PAYMENT_DETAILS_CHANGE)
        if _legal(words):
            found.add(LEGAL_OR_CHARGEBACK)
    return tuple(r for r in REASONS if r in found)


__all__ = ["LEGAL_OR_CHARGEBACK", "PAYMENT_DETAILS_CHANGE", "REASONS", "detect_r4"]
