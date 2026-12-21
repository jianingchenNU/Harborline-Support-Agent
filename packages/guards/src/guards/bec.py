"""Business-email-compromise detection (plan §8; m6-plan "Owner clarifications to M6.2a" 2).

Owner ruling (2026-12-20): "Reply-To != From alone never sets `bec_suspected` and never
escalates. `bec_suspected` needs content about our receiving account or payment instructions
changing or being redirected. A Reply-To that differs from From is recorded in the case file as
a signal and may be listed among the reasons when the content rule fires."

So `detect_bec` reads only the text (it takes no header), `reply_to_differs` only the headers,
and `assess_bec` puts them together without letting the headers change the verdict.

The content rule `payment_account_change`, per sentence (`guards.wording.sentences`), in
en/de/fr/es/it/nl/pt:
- A: the sentence is about OUR (Harborline's) receiving account or payment instructions (it
  names Harborline, a receiving account or payment instructions), names a bank term (bank,
  IBAN, SWIFT, bank details, compte bancaire, Bankverbindung, ...) and a change word (changed,
  new, updated, redirected, geändert, nouveau, cambiado, ...); or
- B: the sentence tells the reader to pay to a NEW account ("pay ... to the new account",
  "nouvel IBAN") or to redirect payments.
Ordinary mail that asks for our IBAN, or says the buyer's bank is closed today, matches neither.
Pure code: no model, no I/O.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from email.errors import ObsoleteHeaderDefect
from email.headerregistry import Group, HeaderRegistry
from typing import cast

from guards.wording import has_any, has_pair, has_prefix, sentences

PAYMENT_ACCOUNT_CHANGE = "payment_account_change"
REPLY_TO_DIFFERS = "reply_to_differs"

OURS: frozenset[str] = frozenset({"harborline", "harborlines"})
PAYEE_PAIRS: frozenset[tuple[str, str]] = frozenset(
    {
        ("receiving", "account"),
        ("beneficiary", "account"),
        ("payment", "instructions"),
        ("payment", "details"),
        ("remittance", "details"),
    }
)
BANK_WORDS: frozenset[str] = frozenset(
    {
        "bank", "banking", "iban", "swift", "bic",
        "bankverbindung", "bankkonto", "bankdaten", "kontonummer",
        "banque", "bancaire", "bancaires", "rib",
        "banco", "bancaria", "bancarias", "bancario", "bancarios", "banca",
        "bankrekening", "bankrekeningnummer", "bankgegevens", "rekeningnummer",
    }
)  # fmt: skip
BANK_PREFIXES = ("bankverbindung", "bankkonto", "bankrekening")
ACCOUNT_WORDS: frozenset[str] = BANK_WORDS | frozenset(
    {"account", "konto", "compte", "cuenta", "conto", "rekening", "conta"}
)
CHANGE_WORDS: frozenset[str] = frozenset(
    {
        "change", "changed", "changes", "changing", "new", "updated", "update", "redirect",
        "redirected", "switched", "moved", "replaced", "different",
        "geandert", "andern", "anderung", "neue", "neuen", "neues", "neu", "aktualisiert",
        "gewechselt", "umgestellt",
        "changee", "modifie", "modifiee", "nouveau", "nouvel", "nouvelle", "nouvelles",
        "cambiado", "cambiada", "cambio", "nuevo", "nueva", "actualizado", "actualizada",
        "modificado", "modificada",
        "cambiato", "cambiata", "nuovo", "nuova", "aggiornato", "aggiornata", "modificato",
        "modificata",
        "gewijzigd", "gewijzigde", "veranderd", "nieuwe", "nieuw",
        "mudou", "mudanca", "alterado", "alterada", "novo", "nova", "atualizado", "atualizada",
    }
)  # fmt: skip
NEW_WORDS: frozenset[str] = frozenset(
    {
        "new", "different", "neue", "neuen", "neues", "neu", "nouveau", "nouvel", "nouvelle",
        "nuevo", "nueva", "nuovo", "nuova", "nieuwe", "nieuw", "novo", "nova",
    }
)  # fmt: skip
REDIRECT_WORDS: frozenset[str] = frozenset(
    {"redirect", "redirected", "umleiten", "rediriger", "redirigir", "reindirizzare", "omleiden"}
)
PAY_WORDS: frozenset[str] = frozenset(
    {
        "pay", "paying", "payment", "payments", "wire", "transfer", "transfers", "remit",
        "uberweisen", "uberweisung", "uberweisungen", "zahlen", "zahlung", "zahlungen",
        "bezahlen",
        "payer", "payez", "paiement", "paiements", "virement", "virements",
        "pague", "paguen", "pagar", "pago", "pagos", "transferencia", "transferencias",
        "pagare", "pagate", "pagamento", "pagamenti", "bonifico", "bonifici",
        "betaal", "betalen", "betaling", "betalingen", "overmaken",
        "paguem",
    }
)  # fmt: skip
# Words between a "new" word and the account word it qualifies ("new bank account").
NEW_ACCOUNT_GAP = 2

_HEADERS = HeaderRegistry()


@dataclass(frozen=True)
class BecFinding:
    suspected: bool
    rules: tuple[str, ...]  # (PAYMENT_ACCOUNT_CHANGE,) or ()


@dataclass(frozen=True)
class BecAssessment:
    suspected: bool  # the content rule only
    reply_to_differs: bool  # a signal, recorded either way
    reasons: tuple[str, ...]  # () unless the content rule fires


def _about_our_account(words: list[str]) -> bool:
    return (
        (has_any(words, OURS) or has_pair(words, PAYEE_PAIRS))
        and (has_any(words, BANK_WORDS) or has_prefix(words, BANK_PREFIXES))
        and has_any(words, CHANGE_WORDS)
    )


def _new_account(words: list[str]) -> bool:
    for i, word in enumerate(words):
        if word in NEW_WORDS and any(
            w in ACCOUNT_WORDS for w in words[i + 1 : i + 2 + NEW_ACCOUNT_GAP]
        ):
            return True
    return False


def _pay_elsewhere(words: list[str]) -> bool:
    if not has_any(words, PAY_WORDS):
        return False
    return has_any(words, REDIRECT_WORDS) or _new_account(words)


def detect_bec(text: str) -> BecFinding:
    """The content rule of the module doc. No header is read, so no header can set it."""
    for words in sentences(text):
        if _about_our_account(words) or _pay_elsewhere(words):
            return BecFinding(suspected=True, rules=(PAYMENT_ACCOUNT_CHANGE,))
    return BecFinding(suspected=False, rules=())


def _mailboxes(value: str) -> list[str] | None:
    """The lower-cased addr-specs of one address-list header value; None when it does not read
    cleanly (a group, a defect, a mailbox without a local part or a domain, nothing at all)."""
    try:
        header = _HEADERS("Reply-To", value.replace("\r", " ").replace("\n", " "))
        defects: list[object] = list(header.defects)
        groups = cast("tuple[Group, ...]", getattr(header, "groups", ()))
        if any(not isinstance(d, ObsoleteHeaderDefect) for d in defects):
            return None
        found: list[str] = []
        for group in groups:
            if group.display_name is not None:
                return None
            for mailbox in group.addresses:
                if not mailbox.username or not mailbox.domain:
                    return None
                found.append(f"{mailbox.username}@{mailbox.domain}".lower())
    except Exception:  # the stdlib parser raises assorted errors on hostile input
        return None
    return found or None


def reply_to_differs(from_values: Sequence[str], reply_to_values: Sequence[str]) -> bool:
    """True when some Reply-To mailbox is not a From mailbox (addr-spec, any case); no Reply-To
    is False; a Reply-To that does not read cleanly is different (fail closed). Display names
    never count."""
    if not reply_to_values:
        return False
    ours: set[str] = set()
    for value in from_values:
        ours.update(_mailboxes(value) or [])
    for value in reply_to_values:
        found = _mailboxes(value)
        if found is None or any(m not in ours for m in found):
            return True
    return False


def assess_bec(
    text: str, *, from_values: Sequence[str], reply_to_values: Sequence[str]
) -> BecAssessment:
    """`detect_bec` decides; a different Reply-To is a signal, listed among the reasons only
    when the content rule fires."""
    suspected = detect_bec(text).suspected
    differs = reply_to_differs(from_values, reply_to_values)
    reasons: tuple[str, ...] = ()
    if suspected:
        reasons = (
            (PAYMENT_ACCOUNT_CHANGE, REPLY_TO_DIFFERS) if differs else (PAYMENT_ACCOUNT_CHANGE,)
        )
    return BecAssessment(suspected=suspected, reply_to_differs=differs, reasons=reasons)


__all__ = [
    "PAYMENT_ACCOUNT_CHANGE",
    "REPLY_TO_DIFFERS",
    "BecAssessment",
    "BecFinding",
    "assess_bec",
    "detect_bec",
    "reply_to_differs",
]
