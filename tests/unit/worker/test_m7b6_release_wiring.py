# ruff: noqa: F811
"""M7.B6 wiring, no database: the job id, the registration of `release_reply`, its forgotten
result, what `start` puts into the job context, and the places that hand a mail to the port."""

from __future__ import annotations

import ast
import uuid
from pathlib import Path
from typing import Any

import pytest
from test_m64_worker_start import (
    replay_settings,
    stub_collaborators,
    worker_env,  # noqa: F401  (pytest fixture)
)

REPO = Path(__file__).resolve().parents[3]


class Pool:
    def __init__(self) -> None:
        self.jobs: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    async def enqueue_job(self, function: str, *args: Any, **kwargs: Any) -> None:
        self.jobs.append((function, args, kwargs))


async def test_the_release_job_has_the_drafts_own_id() -> None:
    from api.inbound import ArqEnqueuer

    pool, draft = Pool(), uuid.uuid4()
    enqueuer: Any = ArqEnqueuer(pool)
    await enqueuer.enqueue_release(draft)
    await enqueuer.enqueue_release(draft)
    wanted = ("release_reply", (str(draft),), {"_job_id": f"release:{draft}"})
    assert pool.jobs == [wanted, wanted]


def test_the_worker_runs_release_reply() -> None:
    import worker.main as wm

    assert "release_reply" in [f.__name__ for f in wm.WorkerSettings.functions]


async def test_a_finished_release_job_can_be_queued_again() -> None:
    """arq refuses a job id while its result exists: "Release again" would queue nothing."""
    from arq.constants import result_key_prefix

    import worker.main as wm

    deleted: list[str] = []

    class Redis:
        async def delete(self, key: str) -> None:
            deleted.append(key)

    job_id = f"release:{uuid.uuid4()}"
    await wm.forget_inbound_result({"job_id": job_id, "redis": Redis()})
    assert deleted == [result_key_prefix + job_id]


async def test_the_job_context_holds_the_outbound_port_and_the_from_address(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import worker.main as wm

    captured = stub_collaborators(monkeypatch)
    ctx: dict[str, Any] = {}
    settings = replay_settings().model_copy(update={"smtp_from": "desk@harborline.example"})
    await wm.start(ctx, settings)
    (deps,) = captured
    assert ctx["outbound"] is deps.outbound
    assert ctx["reply_from"] == "desk@harborline.example" == deps.reply_from


def test_a_mail_is_handed_to_the_port_in_two_places_only() -> None:
    """The send of a reply is one piece of code for the graph and the release job (extracted from
    `send_reply`, not copied); the other place is the SLA job's holding reply."""
    found: list[str] = []
    for root in ("apps", "packages"):
        for source in (REPO / root).glob("*/src/**/*.py"):
            for node in ast.walk(ast.parse(source.read_text())):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "send"
                    and "outbound" in ast.unparse(node.func.value)
                ):
                    found.append(source.relative_to(REPO).as_posix())
    assert len(found) == 2, found
    assert "apps/worker/src/worker/sla.py" in found
