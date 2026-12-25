"""The public demo (M9.1): its state file, and a process that runs only while the demo is up.

The reset container writes the state file; every other container of the stack reads it (read-only
mount). `python -m common.public_demo <command...>` starts the command when the state is "up",
ends it when a reset begins, and starts it again for the next hour, so that nothing of the hour
before stays in a process: not the fake ERP, not an open connection, not a job. Standard library
only.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

STATE_ENV = "HARBORLINE_PUBLIC_DEMO_STATE"
UP, RESETTING = "up", "resetting"
POLL_S = 0.5
END_S = 20.0  # then the command is killed
# Without a reset for this long after its time the demo closes: a dead reset leaves nothing open
OVERDUE = timedelta(minutes=10)


@dataclass(frozen=True, slots=True)
class DemoState:
    state: str
    epoch: str
    next_reset_at: datetime


def read_state(path: Path) -> DemoState | None:
    """None when the file is missing or not readable as a state."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        at = datetime.fromisoformat(raw["next_reset_at"])
        if raw["state"] not in (UP, RESETTING) or at.tzinfo is None:
            return None
        return DemoState(state=raw["state"], epoch=str(raw["epoch"]), next_reset_at=at)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_state(path: Path, state: DemoState) -> None:
    """In one step: a reader sees the old file or the new one."""
    new = path.with_name(f".{path.name}.new")
    body = {
        "state": state.state,
        "epoch": state.epoch,
        "next_reset_at": state.next_reset_at.isoformat(),
    }
    new.write_text(json.dumps(body) + "\n", encoding="utf-8")
    new.chmod(0o644)
    os.replace(new, path)


def refuses_to_start() -> bool:
    """The compose file passes on that an Anthropic key is set, never the key."""
    if not os.environ.get("HARBORLINE_ANTHROPIC_KEY_PRESENT"):
        return False
    print("the public demo refuses to start while ANTHROPIC_API_KEY is set", flush=True)
    return True


def is_up(state: DemoState | None, now: datetime) -> bool:
    return state is not None and state.state == UP and now < state.next_reset_at + OVERDUE


def _end(process: subprocess.Popen[bytes]) -> None:
    process.terminate()
    try:
        process.wait(timeout=END_S)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def run_while_up(command: Sequence[str], path: Path) -> int:
    """Until SIGTERM (0), or until the command ends by itself (its code; Docker starts it again)."""
    stop = False

    def on_term(*_: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    process: subprocess.Popen[bytes] | None = None
    epoch = ""
    try:
        while not stop:
            now = read_state(path)
            up = is_up(now, datetime.now(UTC))
            if process is not None:
                code = process.poll()
                if code is not None:
                    process = None
                    return code or 1
                if not up or (now is not None and now.epoch != epoch):
                    _end(process)
                    process = None
            elif up and now is not None:
                epoch = now.epoch
                process = subprocess.Popen(list(command))  # noqa: S603  # from the compose file
            time.sleep(POLL_S)
        return 0
    finally:
        if process is not None:
            _end(process)


def main() -> int:
    if len(sys.argv) < 2 or not os.environ.get(STATE_ENV):
        print(f"usage: {STATE_ENV}=<file> python -m common.public_demo <command...>")
        return 2
    if refuses_to_start():
        return 1
    return run_while_up(sys.argv[1:], Path(os.environ[STATE_ENV]))


if __name__ == "__main__":
    raise SystemExit(main())
