"""Child process of the M5.4c SIGKILL test (T-RES-1).

    python -m fakes.m54c_runner --root DIR --job inbound|resume --id UUID --mcp-url URL \
        --qty N --mode park|run --lease-seconds S

The real worker job (`process_inbound_message` or `resume_approval`), the real pipeline, the
worker role's Postgres and an `AsyncPostgresSaver`; commerce-mcp is reached over HTTP with the
real `McpHttpToolCaller` (the service token is in `MCP_SERVICE_TOKEN` of the environment, never
on the command line); only the model is a fake (`claim_model`, the same as the in-process tests).

Files under `--root`: `parked` (written after the inbound job returned `parked`), `at_write`
(mode `park`: written, then the process sleeps for an hour, so the parent can SIGKILL it).
stdout: one JSON line `{"result": ...}`.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pydantic import SecretStr

from fakes.contacts import FakeContactLookup, contacts_for
from fakes.durable_env import DirObjectStore, make_worker_engine, open_saver
from fakes.m54c_env import claim_model
from fakes.sop_env import make_sop_deps


async def run(args: argparse.Namespace) -> dict[str, Any]:
    root: Path = args.root
    engine = make_worker_engine()
    factory: Any = importlib.import_module("common.db").make_session_factory(engine)
    caller_cls: Any = importlib.import_module("agent.tools.mcp_http").McpHttpToolCaller
    caller = caller_cls(args.mcp_url, SecretStr(os.environ["MCP_SERVICE_TOKEN"]))
    schemas = await caller.list_tool_schemas()

    async def call(name: str, arguments: dict[str, Any], *, meta: Any) -> Any:
        if args.mode == "park" and args.job == "resume" and name.startswith("issue_"):
            (root / "at_write").write_text(str(os.getpid()))
            await asyncio.sleep(3600)  # the parent kills this process right before the write
        return await caller(name, arguments, meta=meta)

    deps = make_sop_deps(
        SimpleNamespace(store=DirObjectStore(root / "store"), factory=factory),  # type: ignore[arg-type]
        model=claim_model(qty=args.qty),
        mcp_call_tool=call,
        schemas=schemas,
        factory=factory,
        store=DirObjectStore(root / "store"),
        clock=lambda: datetime.now(UTC),
        contacts=FakeContactLookup(contacts_for(args.address)),  # the test's own verified address
    )
    build_pipeline: Any = importlib.import_module("agent.pipeline").build_pipeline
    worker_main: Any = importlib.import_module("worker.main")
    job = (
        worker_main.process_inbound_message
        if args.job == "inbound"
        else worker_main.resume_approval
    )
    try:
        async with open_saver() as saver:
            ctx: dict[str, Any] = {
                "session_factory": factory,
                "pipeline": build_pipeline(deps, checkpointer=saver),
                "holder": f"runner-{args.job}-{os.getpid()}",
                "lease_duration": timedelta(seconds=args.lease_seconds),
                "redis": SimpleNamespace(enqueue_job=_noop, delete=_noop),
            }
            try:
                result = await job(ctx, args.id)
            except Exception as exc:  # arq.worker.Retry and friends
                return {"result": "raised", "error": type(exc).__name__, "detail": str(exc)[:300]}
            if result == "parked":
                (root / "parked").write_text(str(os.getpid()))
            return {"result": result}
    finally:
        await engine.dispose()


async def _noop(*_a: Any, **_k: Any) -> None:
    return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--job", required=True, choices=["inbound", "resume"])
    parser.add_argument("--id", required=True)
    parser.add_argument("--mcp-url", required=True)
    parser.add_argument("--qty", required=True, type=int)
    parser.add_argument("--mode", default="run", choices=["park", "run"])
    parser.add_argument("--lease-seconds", required=True, type=float)
    parser.add_argument("--address", required=True)
    print(json.dumps(asyncio.run(run(parser.parse_args()))), flush=True)


if __name__ == "__main__":
    main()
