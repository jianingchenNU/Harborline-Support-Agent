"""Why a model call gave no answer, as the reason a ticket or a requested draft carries."""

from __future__ import annotations

from agent.llm.ledger import BUDGET_REASONS, BudgetRefused

MODEL_UNAVAILABLE = "model_unavailable"
BUDGET_EXCEEDED = "budget_exceeded"  # the call was not made: no money left for it


def budget_refused(err: BaseException) -> bool:
    return isinstance(err, BudgetRefused) and err.reason in BUDGET_REASONS


def failure_reason(err: BaseException) -> str:
    return BUDGET_EXCEEDED if budget_refused(err) else MODEL_UNAVAILABLE


__all__ = ["BUDGET_EXCEEDED", "MODEL_UNAVAILABLE", "budget_refused", "failure_reason"]
