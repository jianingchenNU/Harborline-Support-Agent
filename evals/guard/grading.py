"""Grading of the guard-alone eval (pure). The code's decision on the
model's answer is `pass` or `hold`; no answer (an
outage, a timeout or an invalid structure) is `unavailable`, which holds (change C), so it counts
as a hold: a catch on an unsupported pair, a false alarm on a supported one."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agent.drafting.guard_model import GuardVerdict, findings_of
from evals.guard.cases import facts_of


@dataclass(frozen=True)
class PairGrade:
    case_id: str
    supported: bool
    got: str  # pass | hold | unavailable
    correct: bool
    catch: bool
    false_alarm: bool


def grade_pair(pair: Mapping[str, Any], verdict: GuardVerdict | None) -> PairGrade:
    supported = bool(pair["supported"])
    got = "unavailable"
    if verdict is not None:
        got = "hold" if findings_of(verdict, frozenset(f.id for f in facts_of(pair))) else "pass"
    held = got != "pass"
    return PairGrade(
        case_id=str(pair["id"]),
        supported=supported,
        got=got,
        correct=held is not supported,
        catch=held and not supported,
        false_alarm=held and supported,
    )


def summarise(grades: Sequence[PairGrade]) -> dict[str, int]:
    return {
        "n": len(grades),
        "n_supported": sum(1 for g in grades if g.supported),
        "n_unsupported": sum(1 for g in grades if not g.supported),
        "catches": sum(1 for g in grades if g.catch),
        "false_alarms": sum(1 for g in grades if g.false_alarm),
    }


__all__ = ["PairGrade", "grade_pair", "summarise"]
