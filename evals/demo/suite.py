"""The `demo` suite of `evals.run` (M6.4): `make test-live SUITE=demo` records the demo cassettes
on the host through `evals.demo.record` (named-only; never in `make eval`)."""

from __future__ import annotations

from typing import Any

from evals.base import SuiteReport


class DemoSuite:
    name = "demo"

    async def run(self, model: Any, *, record: bool = False) -> SuiteReport:
        """`model` is the cassette router `evals.run` built (`cassette_router`, the containers'
        router): recording or replaying on the host against the running demo stack."""
        from common.config import get_settings
        from evals.demo.driver import load_cases
        from evals.demo.record import RECORDED_PATH, HostProbes, StackRunner, execute

        settings = get_settings()
        lines: list[str] = []

        def out(line: str) -> None:
            lines.append(line)
            print(line)

        code, result = await execute(
            settings,
            record=record,
            probes=HostProbes(settings),
            runner=StackRunner(settings, model, out=out),
            recorded_path=RECORDED_PATH,
            out=out,
        )
        cases = len(load_cases())
        misses = sorted(result.misses) if result is not None else []
        failures = [x for x in lines if x.startswith("refused:")]
        passed = cases - len(misses) if result is not None else 0
        return SuiteReport(
            suite=self.name, cases=cases, passed=passed, failures=failures, misses=misses,
            metrics={"exit": code},
        )  # fmt: skip


__all__ = ["DemoSuite"]
