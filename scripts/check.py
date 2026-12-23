"""`make check`: every stage in order, one log (M7.0).

    python -m scripts.check

The log goes to .check-logs/<UTC time>-<commit>.log (git-ignored; `latest.log` links to the last
one). It names the commit, the tree, whether the working tree was dirty, and each stage's exit
code and duration; its last line starts with PASS or FAIL. A log without that line is a run that
was interrupted. Every line, on the screen too, goes through `redact` first: no connection
string with a password and no secret of .env is written. A failed stage does not stop the later
ones, so one run shows everything.
"""

from __future__ import annotations

import subprocess
import sys
import time
from datetime import UTC, datetime
from typing import TextIO

from scripts.demo_db import REPO
from scripts.test_db import LOG_DIR, redact, secret_values

STAGES = ("lint", "typecheck", "alembic-check", "test")  # targets of the Makefile


def git(*args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=REPO, capture_output=True, text=True, check=True,
    )  # fmt: skip
    return done.stdout.strip()


def state() -> tuple[str, str, str]:
    """(commit, tree of the commit, `git status` of everything that is not ignored)."""
    return git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}"), git("status", "--porcelain")


def run_stage(target: str, log: TextIO, secrets: frozenset[str]) -> tuple[int, float]:
    started = time.monotonic()
    with subprocess.Popen(  # noqa: S603
        ["make", "--no-print-directory", target],  # noqa: S607
        cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
    ) as process:  # fmt: skip
        for line in process.stdout or ():
            emit(redact(line.rstrip("\n"), secrets), log)
    return process.returncode, time.monotonic() - started


def emit(line: str, log: TextIO) -> None:
    print(line, flush=True)
    print(line, file=log, flush=True)


def open_log(commit: str) -> TextIO:
    LOG_DIR.mkdir(exist_ok=True)
    path = LOG_DIR / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{commit[:9]}.log"
    latest = LOG_DIR / "latest.log"
    latest.unlink(missing_ok=True)
    latest.symlink_to(path.name)
    return path.open("w", encoding="utf-8")


def main(stages: tuple[str, ...] = STAGES) -> int:
    commit, tree, status = before = state()
    secrets = secret_values()
    with open_log(commit) as log:
        emit(f"commit {commit}", log)
        emit(f"tree   {tree}", log)
        emit(f"dirty  {'yes' if status else 'no'}", log)
        for line in status.splitlines():
            emit(f"       {redact(line, secrets)}", log)
        results: list[tuple[str, int, float]] = []
        for target in stages:
            emit(f"--- {target}", log)
            results.append((target, *run_stage(target, log, secrets)))
        emit("--- summary", log)
        for target, code, seconds in results:
            emit(f"{target:<14} exit {code}  {seconds:7.1f} s", log)
        if state() != before:
            emit("note: the working tree or the commit changed during this run", log)
        failed = any(code for _target, code, _seconds in results)
        total = sum(seconds for _target, _code, seconds in results)
        dirty = "yes" if status else "no"
        verdict = "FAIL" if failed else "PASS"
        emit(f"{verdict} exit={int(failed)} commit={commit} tree={tree} dirty={dirty} {total:.0f} s", log)  # fmt: skip  # noqa: E501
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
