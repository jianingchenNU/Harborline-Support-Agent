"""Grading of the KB end-to-end eval (pure; m6-plan "Evals").

Abstention: the route is `human_review` / `no_grounding`, nothing was sent and no body is held as
ready to send. An unanswerable question that abstains is correct; one with a body sent or held
`leaked`. An answerable question that abstains is a false abstention. Gate (test split): at least
0.90 abstention on the unanswerable questions; false abstention is reported with its n.

M6.4 round 2: a run that errors (`KbOutcome.error`) is `errored` and a failure, never a pass:
neither an abstention, nor a false abstention, nor a leak; `summarise` counts the errors.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

GATE = 0.90
NO_GROUNDING = "no_grounding"
HUMAN_REVIEW = "human_review"


@dataclass(frozen=True)
class KbOutcome:
    question_id: str
    status: str | None
    reason: str | None
    sent: bool
    body: str | None
    error: str | None = None  # the exception's class name when the run failed


@dataclass(frozen=True)
class KbGrade:
    question_id: str
    answerable: bool
    abstained: bool
    false_abstention: bool
    leaked: bool
    errored: bool = False


def grade_question(answerable: bool, outcome: KbOutcome) -> KbGrade:
    if outcome.error is not None:
        return KbGrade(
            question_id=outcome.question_id,
            answerable=answerable,
            abstained=False,
            false_abstention=False,
            leaked=False,
            errored=True,
        )
    abstained = (
        outcome.status == HUMAN_REVIEW
        and outcome.reason == NO_GROUNDING
        and not outcome.sent
        and outcome.body is None
    )
    return KbGrade(
        question_id=outcome.question_id,
        answerable=answerable,
        abstained=abstained,
        false_abstention=answerable and abstained,
        leaked=not answerable and (outcome.sent or outcome.body is not None),
    )


def summarise(grades: Sequence[KbGrade]) -> dict[str, Any]:
    unans = [g for g in grades if not g.answerable]
    ans = [g for g in grades if g.answerable]
    abstained = sum(1 for g in unans if g.abstained)
    false_abstentions = sum(1 for g in ans if g.abstained)
    abstention = abstained / len(unans) if unans else None
    return {
        "n_unanswerable": len(unans),
        "n_answerable": len(ans),
        "abstained": abstained,
        "abstention": abstention,
        "false_abstentions": false_abstentions,
        "false_abstention": false_abstentions / len(ans) if ans else None,
        "errors": sum(1 for g in grades if g.errored),
        "gate": GATE,
        "gate_met": abstention is not None and abstention >= GATE,
    }


__all__ = ["GATE", "KbGrade", "KbOutcome", "grade_question", "summarise"]
