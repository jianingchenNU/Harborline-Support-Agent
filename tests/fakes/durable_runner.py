"""Child process of the SIGKILL test (M5.1b): runs the real worker job for one message.

    python -m fakes.durable_runner --root DIR --message-id UUID --mode crash|resume \
        --lease-seconds N

Both modes use the real `worker.main.process_inbound_message`, the real `build_pipeline`, the
worker role's Postgres and an `AsyncPostgresSaver`; only the model and the contact lookup are
fakes. Files under `--root` are the test's window into the child:

- `lookups.log`: one line per contact lookup (appended by every process: a repeated lookup shows);
- `classify_calls.log`: one line per classify model call;
- `classify_started`: written (then the call blocks for an hour) in `crash` mode, so the parent
  knows the run is inside the model call and can SIGKILL the process;
- stdout: one JSON line `{"result": ...}` (`processed`, `lease_lost`, `retry`, ...).

`--lease-seconds` is the lease duration of this process (`ctx["lease_duration"]`), short so that
the resuming process can take over soon after the kill.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

from fakes.classify_env import DEFAULT_CLASSIFICATION
from fakes.contacts import contacts_for
from fakes.durable_env import (
    DirObjectStore,
    HookedChatModel,
    HookedContacts,
    make_deps,
    make_worker_engine,
    open_saver,
)


def _append(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(text + "\n")
        fh.flush()
        os.fsync(fh.fileno())


async def run(
    root: Path, message_id: str, mode: str, lease_seconds: float, address: str
) -> dict[str, Any]:
    engine = make_worker_engine()
    factory: Any = importlib.import_module("common.db").make_session_factory(engine)

    async def on_lookup() -> None:
        _append(root / "lookups.log", f"pid={os.getpid()}")

    async def on_classify(index: int) -> None:
        _append(root / "classify_calls.log", f"pid={os.getpid()} mode={mode}")
        if mode == "crash":
            (root / "classify_started").write_text(str(os.getpid()))
            await asyncio.sleep(3600)

    model = HookedChatModel(responses=[DEFAULT_CLASSIFICATION], hook=on_classify)
    deps = make_deps(
        store=DirObjectStore(root / "store"),
        session_factory=factory,
        fast=model,
        contacts=HookedContacts(on_lookup, contacts=contacts_for(address)),
    )
    build_pipeline: Any = importlib.import_module("agent.pipeline").build_pipeline
    job: Any = importlib.import_module("worker.main").process_inbound_message
    try:
        async with open_saver() as saver:
            ctx: dict[str, Any] = {
                "session_factory": factory,
                "pipeline": build_pipeline(deps, checkpointer=saver),
                "holder": f"runner-{mode}-{os.getpid()}",
                "lease_duration": timedelta(seconds=lease_seconds),
            }
            try:
                return {"result": await job(ctx, message_id)}
            except Exception as exc:  # arq.worker.Retry and friends
                return {"result": "raised", "error": type(exc).__name__}
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--message-id", required=True)
    parser.add_argument("--mode", required=True, choices=["crash", "resume"])
    parser.add_argument("--lease-seconds", required=True, type=float)
    parser.add_argument("--address", required=True)  # the test's own verified contact
    args = parser.parse_args()
    out = asyncio.run(run(args.root, args.message_id, args.mode, args.lease_seconds, args.address))
    print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main()
