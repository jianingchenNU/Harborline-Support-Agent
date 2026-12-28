"""Cost ledger (M3.7; owner decisions "budget" and H, changelog v1.1.5).

One append-only JSON Lines file (`evals/ledger/ledger.jsonl`, committed). Before a live call a
`reservation` line with the worst-case cost is written and synced to disk; after the call a
`usage` line with the actual cost follows. A request that raised after its reservation is closed
by a `failure` line instead (SOP dev tuning 2, agent decision 2026-12-20): it carries the
reserved worst case as its cost and the exception's type name (`error`, never a message);
"billing of rejected requests is not stated by Anthropic (researcher 2026-12-20)", so that cost
COUNTS AS SPENT in every total and cap check. An `override` line (owner ruling 2026-12-20: a
re-recording of a split with a committed results file is logged) records who overrode what and
why; it costs nothing and closes nothing. Each reservation has at most one closing line
(usage or failure). Totals are always computed from the file: a reservation without a closing
line counts at its worst case, so a crash mid-call cannot under-count. Money is whole micro-USD
(1 USD = 1,000,000); every number in the file is an integer. Anything unexpected in the file is
an error (fail closed).

`reserve` checks, in this order: unknown model, more than `Caps.input_tokens` input tokens, then
the run, phase and project caps. The phase cap is the cap of the ledger's own phase (caps are per
phase since M5.0). A refusal writes nothing.

Phases are a closed set (`KNOWN_PHASES`, M3 gate round 1): a ledger cannot be built for another
phase, and a file line that names another phase is an error. A made-up phase would otherwise
start with an empty phase total and sidestep the phase cap.

A ledger may name read-only `baseline` ledger files (M5.0b, owner ruling A: the runtime ledger
shares the caps with the committed eval ledger). Their lines count toward the phase and project
totals, never the run total; they are parsed with the same strict parser (fail closed), read under
a shared lock and never written. A missing baseline file is an error, except the ledger's own path,
which is ignored as a baseline (it is already counted once).

Live use (M8.1, owner 2026-12-24) has caps of its own, `live_caps`: per UTC day of the ledger's
clock and per case (the ticket), both computed from this file like every other total, so they
hold across restarts. `day_total` reads the sum of a day for the console.
"""

from __future__ import annotations

import fcntl
import json
import os
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, Self, cast

from agent.llm.prices import PriceTable
from common.time import utcnow

MAX_INPUT_TOKENS = 20_000
LIVE_MAX_INPUT_TOKENS = 30_000  # live use only (owner 2026-12-24)

# The phases with a live-call budget (changelog v1.1.5). Adding one is a code change the owner
# reviews; nothing on the command line or in the environment names a phase.
KNOWN_PHASES: frozenset[str] = frozenset({"M3", "M4", "M5", "M6", "M8", "M10"})

# The phase of every live call now: eval recording runs (`evals.run` re-exports it) and the
# runtime live mode (M5.0b). The single source of truth; changing it is a reviewed code change.
# "M10" since M10 (owner 2026-12-27), "M8" since M8.0 (owner 2026-12-23), "M6" from M6.0b,
# "M5" from M5.0
CURRENT_PHASE = "M10"

RefusalReason = Literal[
    "unknown_model",
    "input_too_large",
    "run_cap",
    "phase_cap",
    "project_cap",
    "day_cap",
    "case_cap",
]
# Refused because of money, not because of the request itself
BUDGET_REASONS: frozenset[RefusalReason] = frozenset(
    {"run_cap", "phase_cap", "project_cap", "day_cap", "case_cap"}
)
NO_CASE = "-"  # a call outside any case: no cap per case
LIVE_DAY_MICRO_USD = 500_000  # USD 0.50 per UTC day of live use (owner 2026-12-24)

_COMMON_TEXT = ("id", "run_id", "phase", "suite", "case_id", "model", "at")
_RESERVATION_INTS = ("input_tokens", "max_output_tokens", "cost_micro_usd")
_FAILURE_INTS = ("cost_micro_usd",)
_OVERRIDE_TEXT = ("id", "run_id", "phase", "suite", "results_file", "reason", "at")
_USAGE_INTS = (
    "input_tokens",
    "output_tokens",
    "cache_write_tokens",
    "cache_read_tokens",
    "cost_micro_usd",
)


# Phase caps in micro-USD (changelog v1.1.5; M5 USD 3.00 from task M5.0, changelog v1.1.15;
# M6 USD 3.00 from task M6.0b, owner decision 4, 2026-12-20).
# The keys are exactly KNOWN_PHASES. Raising one is a reviewed code change.
DEFAULT_PHASE_CAPS: Mapping[str, int] = MappingProxyType(
    {
        "M3": 1_000_000,  # USD 1.00
        "M4": 1_000_000,  # USD 1.00 (owner decision 2026-12-17)
        "M5": 3_000_000,  # USD 3.00 (owner decision at M5 start, task M5.0)
        "M6": 3_000_000,  # USD 3.00 (owner decision 4, 2026-12-20, task M6.0b)
        "M8": 1_700_000,  # USD 1.70 (owner 2026-12-24; 1.00 before)
        "M10": 1_000_000,  # USD 1.00 (owner 2026-12-27)
    }
)


@dataclass(frozen=True)
class Caps:
    """Owner caps (changelog v1.1.5, v1.1.15). Changing one is a reviewed code change: nothing on
    the command line or in the environment raises a cap.

    `phase_micro_usd` is a cap per phase; its keys must equal `KNOWN_PHASES`. An `int` means that
    one cap for every known phase. It is stored as a read-only mapping."""

    run_micro_usd: int = 250_000  # USD 0.25 per run
    phase_micro_usd: Mapping[str, int] | int = field(default_factory=lambda: DEFAULT_PHASE_CAPS)
    project_micro_usd: int = 20_000_000  # USD 20 for the project
    day_micro_usd: int | None = None  # live use only (`live_caps`)
    case_micro_usd: int | None = None  # live use only: per ticket
    input_tokens: int = MAX_INPUT_TOKENS  # of one call

    def __post_init__(self) -> None:
        raw = self.phase_micro_usd
        caps = dict.fromkeys(KNOWN_PHASES, raw) if isinstance(raw, int) else dict(raw)
        if frozenset(caps) != KNOWN_PHASES:
            raise ValueError(
                f"phase caps must name exactly the known phases {sorted(KNOWN_PHASES)}, "
                f"got {sorted(caps)}"
            )
        for phase, cap in caps.items():
            if type(cap) is not int:
                raise ValueError(f"phase cap of {phase} must be an integer micro-USD amount")
        object.__setattr__(self, "phase_micro_usd", MappingProxyType(caps))

    def phase_cap(self, phase: str) -> int:
        caps = self.phase_micro_usd
        return caps if isinstance(caps, int) else caps[phase]  # a mapping after __post_init__


def live_caps(case_micro_usd: int) -> Caps:
    """Live use: USD 0.50 a day and a cap per ticket. The caps of a recording run and of a
    phase do not apply; the project cap does."""
    project = Caps().project_micro_usd
    return Caps(
        run_micro_usd=project,
        phase_micro_usd=project,
        project_micro_usd=project,
        day_micro_usd=LIVE_DAY_MICRO_USD,
        case_micro_usd=case_micro_usd,
        input_tokens=LIVE_MAX_INPUT_TOKENS,
    )


class BudgetRefused(Exception):
    def __init__(self, reason: RefusalReason, message: str) -> None:
        super().__init__(message)
        self.reason: RefusalReason = reason


@dataclass(frozen=True)
class Usage:
    """Billed token counts of one call; `input_tokens` excludes cached tokens."""

    input_tokens: int
    output_tokens: int
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0

    @classmethod
    def from_usage_metadata(cls, meta: Mapping[str, Any]) -> Self:
        """From LangChain `usage_metadata`, whose `input_tokens` includes the cached tokens."""
        details = cast("Mapping[str, Any]", meta.get("input_token_details") or {})
        cache_read = int(details.get("cache_read") or 0)
        cache_write = int(details.get("cache_creation") or 0)
        return cls(
            input_tokens=max(0, int(meta["input_tokens"]) - cache_read - cache_write),
            output_tokens=int(meta["output_tokens"]),
            cache_write_tokens=cache_write,
            cache_read_tokens=cache_read,
        )


@dataclass(frozen=True)
class _Reservation:
    run_id: str
    phase: str
    suite: str
    case_id: str
    model: str
    cost: int
    at: str


@dataclass
class _State:
    reservations: dict[str, _Reservation]
    settled: dict[str, int]

    def total(
        self,
        *,
        run_id: str | None = None,
        phase: str | None = None,
        day: date | None = None,
        case_id: str | None = None,
    ) -> int:
        return sum(
            self.settled.get(rid, res.cost)
            for rid, res in self.reservations.items()
            if (run_id is None or res.run_id == run_id)
            and (phase is None or res.phase == phase)
            and (day is None or _day(res.at) == day)
            and (case_id is None or res.case_id == case_id)
        )


def _day(at: str) -> date:
    """The UTC day of a line's `at`; `ValueError` when it is no time with an offset."""
    moment = datetime.fromisoformat(at)
    if moment.tzinfo is None:
        raise ValueError("a ledger time without an offset")
    return moment.astimezone(UTC).date()


def day_total(path: Path, now: datetime) -> int:
    """What the calls reserved on the UTC day of `now` cost, in micro-USD (0 without a file).
    An unreadable file raises, as it does for a call."""
    if not path.exists():
        return 0
    with path.open("r", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_SH)
        return _parse(handle.read()).total(day=now.astimezone(UTC).date())


def _parse(text: str) -> _State:
    state = _State({}, {})
    for number, line in enumerate(text.splitlines(), start=1):

        def corrupt(why: str, number: int = number) -> ValueError:
            return ValueError(f"corrupt ledger line {number}: {why}")

        try:
            row: Any = json.loads(line)
        except json.JSONDecodeError:
            raise corrupt("not JSON") from None
        if not isinstance(row, dict):
            raise corrupt("not an object")
        obj = cast("dict[str, Any]", row)
        kind = obj.get("type")
        if kind == "override":  # a logged re-recording: no cost, closes nothing
            for name in _OVERRIDE_TEXT:
                if not isinstance(obj.get(name), str):
                    raise corrupt(f"{name} must be a string")
            if obj["phase"] not in KNOWN_PHASES:
                raise corrupt("unknown phase")
            if not obj["reason"].strip():
                raise corrupt("reason must not be blank")
            continue
        if kind not in ("reservation", "usage", "failure"):
            raise corrupt("unknown type")
        for name in _COMMON_TEXT:
            if not isinstance(obj.get(name), str):
                raise corrupt(f"{name} must be a string")
        if obj["phase"] not in KNOWN_PHASES:
            raise corrupt("unknown phase")
        ints = {"reservation": _RESERVATION_INTS, "usage": _USAGE_INTS, "failure": _FAILURE_INTS}
        for name in ints[kind]:
            value = obj.get(name)
            if type(value) is not int or value < 0:
                raise corrupt(f"{name} must be a non-negative integer")
        if kind == "failure" and not isinstance(obj.get("error"), str):
            raise corrupt("error must be a string")
        rid: str = obj["id"]
        if kind == "reservation":
            if rid in state.reservations:
                raise corrupt("duplicate reservation id")
            state.reservations[rid] = _Reservation(
                run_id=obj["run_id"],
                phase=obj["phase"],
                suite=obj["suite"],
                case_id=obj["case_id"],
                model=obj["model"],
                cost=obj["cost_micro_usd"],
                at=obj["at"],
            )
        else:
            if rid not in state.reservations:
                raise corrupt(f"{kind} without a reservation")
            if rid in state.settled:
                raise corrupt("second closing line for one reservation")
            if kind == "failure" and obj["cost_micro_usd"] != state.reservations[rid].cost:
                raise corrupt("failure cost is not the reserved cost")
            state.settled[rid] = obj["cost_micro_usd"]
    return state


class Ledger:
    def __init__(
        self,
        path: Path,
        prices: PriceTable,
        *,
        phase: str,
        run_id: str,
        caps: Caps | None = None,
        clock: Callable[[], datetime] = utcnow,
        baseline: Sequence[Path] = (),
    ) -> None:
        if phase not in KNOWN_PHASES:  # before any use of the path
            raise ValueError(
                f"unknown ledger phase {phase!r}; known phases: {', '.join(sorted(KNOWN_PHASES))}"
            )
        self.path = path
        self.prices = prices
        self.phase = phase
        self.run_id = run_id
        self.caps = caps if caps is not None else Caps()
        self._clock = clock
        own = path.resolve()
        unique: dict[Path, Path] = {}
        for base in baseline:
            resolved = base.resolve()
            if resolved != own:  # the ledger's own file is counted once, as itself
                unique.setdefault(resolved, base)
        self.baseline: tuple[Path, ...] = tuple(unique.values())

    # --- totals (always from the files) --------------------------------------------------

    def _read(self) -> _State:
        if not self.path.exists():
            return _State({}, {})
        return _parse(self.path.read_text(encoding="utf-8"))

    def _read_baseline(self) -> tuple[int, int]:
        """(phase total, project total) of the baseline files: read-only, under a shared lock.
        A missing or corrupt baseline file raises (fail closed)."""
        phase_total = project_total = 0
        for base in self.baseline:
            with base.open("r", encoding="utf-8") as handle:  # FileNotFoundError if missing
                fcntl.flock(handle, fcntl.LOCK_SH)
                try:
                    state = _parse(handle.read())
                except ValueError as exc:
                    raise ValueError(f"baseline ledger {base}: {exc}") from None
            phase_total += state.total(phase=self.phase)
            project_total += state.total()
        return phase_total, project_total

    def run_total(self) -> int:
        return self._read().total(run_id=self.run_id)

    def phase_total(self) -> int:
        base_phase, _ = self._read_baseline()
        return base_phase + self._read().total(phase=self.phase)

    def project_total(self) -> int:
        _, base_project = self._read_baseline()
        return base_project + self._read().total()

    # --- writes --------------------------------------------------------------------------

    def _append_checked(self, build: Callable[[_State], dict[str, Any]]) -> None:
        """Under an exclusive file lock: read the file, let `build` check it and make the new
        line, append it, flush and fsync. `build` raising leaves the bytes untouched, and when
        the file does not exist yet a refusal does not create it (checked against the empty
        state first; the check is repeated under the lock)."""
        if not self.path.exists():
            build(_State({}, {}))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.seek(0)
            row = build(_parse(handle.read()))
            handle.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def override(self, *, suite: str, results_file: str, reason: str) -> str:
        """Write an `override` line (no cost) and return its id: a recording of `suite` goes
        ahead although `results_file` is committed, for `reason` (owner ruling 2026-12-20)."""
        if not reason.strip():
            raise ValueError("an override needs a reason")
        oid = uuid.uuid4().hex

        def build(_state: _State) -> dict[str, Any]:
            return {
                "type": "override",
                "id": oid,
                "run_id": self.run_id,
                "phase": self.phase,
                "suite": suite,
                "results_file": results_file,
                "reason": reason,
                "at": self._clock().isoformat(),
            }

        self._append_checked(build)
        return oid

    def reserve(
        self, *, model: str, input_tokens: int, max_output_tokens: int, suite: str, case_id: str
    ) -> str:
        """Write the reservation line (worst-case cost) and return its id, or refuse."""
        price = self.prices.get(model)
        if price is None:
            raise BudgetRefused("unknown_model", f"model {model!r} is not in the price table")
        if input_tokens > self.caps.input_tokens:
            raise BudgetRefused(
                "input_too_large",
                f"request of {input_tokens} input tokens is over the limit of "
                f"{self.caps.input_tokens}",
            )
        worst = self.prices.cost_micro_usd(
            model, input_tokens=input_tokens, output_tokens=max_output_tokens
        )
        rid = uuid.uuid4().hex
        # Before the own file is opened, so a missing or corrupt baseline leaves nothing behind.
        base_phase, base_project = self._read_baseline()

        def build(state: _State) -> dict[str, Any]:
            now = self._clock()
            checks: list[tuple[RefusalReason, int, int]] = [
                ("run_cap", state.total(run_id=self.run_id), self.caps.run_micro_usd),
                (
                    "phase_cap",
                    base_phase + state.total(phase=self.phase),
                    self.caps.phase_cap(self.phase),
                ),
                ("project_cap", base_project + state.total(), self.caps.project_micro_usd),
            ]
            if self.caps.day_micro_usd is not None:
                today = state.total(day=now.astimezone(UTC).date())
                checks.append(("day_cap", today, self.caps.day_micro_usd))
            if self.caps.case_micro_usd is not None and case_id != NO_CASE:
                checks.append(("case_cap", state.total(case_id=case_id), self.caps.case_micro_usd))
            for reason, spent, cap in checks:
                if spent + worst > cap:
                    raise BudgetRefused(
                        reason,
                        f"{reason}: {spent} + {worst} micro-USD would pass the cap of {cap}",
                    )
            return {
                "type": "reservation",
                "id": rid,
                "run_id": self.run_id,
                "phase": self.phase,
                "suite": suite,
                "case_id": case_id,
                "model": model,
                "at": now.isoformat(),
                "input_tokens": input_tokens,
                "max_output_tokens": max_output_tokens,
                "cost_micro_usd": worst,
                "price": {"source_url": price.source_url, "checked": price.checked.isoformat()},
            }

        self._append_checked(build)
        return rid

    def settle(self, reservation_id: str, usage: Usage) -> int:
        """Write the usage line of a reservation and return the actual cost in micro-USD."""
        cost = 0

        def build(state: _State) -> dict[str, Any]:
            nonlocal cost
            res = state.reservations.get(reservation_id)
            if res is None:
                raise ValueError(f"unknown reservation {reservation_id!r}")
            if reservation_id in state.settled:
                raise ValueError(f"reservation {reservation_id!r} is already closed")
            cost = self.prices.cost_micro_usd(
                res.model,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_write_tokens=usage.cache_write_tokens,
                cache_read_tokens=usage.cache_read_tokens,
            )
            return {
                "type": "usage",
                "id": reservation_id,
                "run_id": res.run_id,
                "phase": res.phase,
                "suite": res.suite,
                "case_id": res.case_id,
                "model": res.model,
                "at": self._clock().isoformat(),
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cache_write_tokens": usage.cache_write_tokens,
                "cache_read_tokens": usage.cache_read_tokens,
                "cost_micro_usd": cost,
            }

        if not self.path.exists():
            raise ValueError(f"unknown reservation {reservation_id!r}")
        self._append_checked(build)
        return cost

    def fail(self, reservation_id: str, error_type: str) -> int:
        """Close a reservation whose request raised: write its `failure` line (the reserved
        worst case as the cost, which counts as spent; `error_type` is the exception's type
        name, never a message) and return the cost in micro-USD. `ValueError` for an unknown
        or already closed reservation, or an `error_type` that is not a bare name."""
        if not error_type.isidentifier():
            raise ValueError("error_type must be an exception type name")
        cost = 0

        def build(state: _State) -> dict[str, Any]:
            nonlocal cost
            res = state.reservations.get(reservation_id)
            if res is None:
                raise ValueError(f"unknown reservation {reservation_id!r}")
            if reservation_id in state.settled:
                raise ValueError(f"reservation {reservation_id!r} is already closed")
            cost = res.cost
            return {
                "type": "failure",
                "id": reservation_id,
                "run_id": res.run_id,
                "phase": res.phase,
                "suite": res.suite,
                "case_id": res.case_id,
                "model": res.model,
                "at": self._clock().isoformat(),
                "cost_micro_usd": cost,
                "error": error_type,
            }

        if not self.path.exists():
            raise ValueError(f"unknown reservation {reservation_id!r}")
        self._append_checked(build)
        return cost

    def open_reservations(self, run_id: str) -> list[str]:
        """The ids of `run_id`'s reservations that have no closing line yet, in file order."""
        state = self._read()
        return [
            rid
            for rid, res in state.reservations.items()
            if res.run_id == run_id and rid not in state.settled
        ]


__all__ = [
    "BUDGET_REASONS",
    "CURRENT_PHASE",
    "DEFAULT_PHASE_CAPS",
    "KNOWN_PHASES",
    "LIVE_DAY_MICRO_USD",
    "LIVE_MAX_INPUT_TOKENS",
    "MAX_INPUT_TOKENS",
    "BudgetRefused",
    "Caps",
    "Ledger",
    "RefusalReason",
    "Usage",
    "day_total",
    "live_caps",
]
