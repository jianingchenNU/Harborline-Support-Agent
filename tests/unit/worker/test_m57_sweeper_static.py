# ruff: noqa: PT018
"""M5.7: the sweeper's registration, its constants and what its code may touch (m5b-plan §8, §9).

Owner decisions (quoted): D-NOMODEL "no model call"; ruling C "no token in checkpoints or logs";
ruling B "lease with fencing". arq (plan ARQ1-ARQ3): cron jobs get a unique id per run and are
never `Retry`ed; `enqueue_job(_job_id)` dedupes only while the job or its result key exists, so
the sweep's ids carry a round / a time bucket.
"""

from __future__ import annotations

import importlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

WORKER_SRC = Path(__file__).resolve().parents[3] / "apps" / "worker" / "src" / "worker"
BUCKET = 300  # seconds


def settings() -> Any:
    return importlib.import_module("worker.main").WorkerSettings


def sweeper() -> Any:
    return importlib.import_module("worker.sweeper")


def sweep_job() -> Any:
    jobs = [j for j in getattr(settings(), "cron_jobs", []) if j.name == "sweeper"]
    assert len(jobs) == 1, "WorkerSettings.cron_jobs has no cron job named 'sweeper'"
    return jobs[0]


def test_the_job_is_a_cron_every_five_minutes_that_also_runs_at_startup() -> None:
    job = sweep_job()
    assert job.coroutine.__name__ == "sweep"
    assert job.coroutine is sweeper().sweep
    assert importlib.import_module("worker.main").sweep is sweeper().sweep
    assert job.minute == set(range(0, 60, 5))
    assert job.run_at_startup is True
    assert job.unique is True
    assert job.max_tries == 1  # never Retry: the next run is the retry


def test_the_sweep_and_the_sla_cron_are_both_registered() -> None:
    assert {j.name for j in settings().cron_jobs} >= {"approval_sla", "sweeper"}


def test_the_limits_follow_the_plan() -> None:
    lease = importlib.import_module("agent.runs.lease")
    module = sweeper()
    assert timedelta(minutes=10) == module.SWEEP_AFTER
    assert lease.LEASE_DURATION + timedelta(minutes=1) < module.SWEEP_AFTER  # with a margin
    assert (3, timedelta(minutes=2)) == (module.SWEEP_ROUNDS, module.RESUME_AFTER)


def test_start_up_hands_the_setting_to_the_job_through_the_context() -> None:
    source = (WORKER_SRC / "main.py").read_text()
    assert "sweeper_enabled" in source
    module = (WORKER_SRC / "sweeper.py").read_text()
    assert 'ctx["sweeper_enabled"]' in module or "sweeper_enabled" in module


def test_the_sweeper_module_reaches_no_model_no_pipeline_and_no_secret() -> None:
    text = (WORKER_SRC / "sweeper.py").read_text()
    for forbidden in (
        "agent.llm",
        "ChatModel",
        'ctx["pipeline"]',
        "approval_tokens",
        "approval_decisions",
        "personal_access_tokens",
        "jwt",
    ):
        assert forbidden not in text, forbidden
    assert "Retry" not in text  # a cron job is never retried (ARQ1)


def test_the_sweeper_never_enqueues_under_the_plain_inbound_or_resume_id() -> None:
    text = (WORKER_SRC / "sweeper.py").read_text()
    assert not re.search(r'["\']inbound:', text)
    assert not re.search(r'f?["\']resume:\{[^}]*\}["\']', text)  # only resume:<id>:sweep:<bucket>


# --- pure helpers (T-SWP-3) -----------------------------------------------------------------------
def at(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def test_the_sweep_job_id_names_the_message_and_the_round() -> None:
    mid = uuid.uuid4()
    assert sweeper().sweep_job_id(mid, 2) == f"sweep:{mid}:2"


def test_the_resume_job_id_names_the_approval_and_the_five_minute_bucket() -> None:
    aid = uuid.uuid4()
    moment = datetime(2026, 12, 16, 9, 7, 31, tzinfo=UTC)
    assert sweeper().resume_job_id(aid, moment) == (
        f"resume:{aid}:sweep:{int(moment.timestamp()) // BUCKET}"
    )


@given(
    aid=st.uuids(),
    start=st.integers(min_value=1_700_000_000, max_value=2_000_000_000),
    offset=st.integers(min_value=0, max_value=BUCKET - 1),
)
def test_property_one_id_within_a_bucket(aid: uuid.UUID, start: int, offset: int) -> None:
    base = start - start % BUCKET
    ids = {sweeper().resume_job_id(aid, at(base + o)) for o in (0, offset, BUCKET - 1)}
    assert len(ids) == 1


@given(
    aid=st.uuids(),
    start=st.integers(min_value=1_700_000_000, max_value=2_000_000_000),
    buckets=st.integers(min_value=1, max_value=1000),
)
def test_property_another_id_in_another_bucket(aid: uuid.UUID, start: int, buckets: int) -> None:
    first = sweeper().resume_job_id(aid, at(start))
    later = sweeper().resume_job_id(aid, at(start + buckets * BUCKET))
    assert first != later
    assert first.startswith(f"resume:{aid}:sweep:") and later.startswith(f"resume:{aid}:sweep:")


@given(mid=st.uuids(), k=st.integers(min_value=1, max_value=3), other=st.uuids())
def test_property_sweep_ids_are_unique_per_message_and_round(
    mid: uuid.UUID, k: int, other: uuid.UUID
) -> None:
    ids = sweeper().sweep_job_id
    assert ids(mid, k) == ids(mid, k)
    assert ids(mid, k) != ids(mid, k + 1)
    assert (ids(mid, k) != ids(other, k)) == (mid != other)
    assert not ids(mid, k).startswith("inbound:")


@pytest.mark.parametrize("k", [1, 2, 3])
def test_the_ids_never_collide_with_the_webhook_or_the_api_ids(k: int) -> None:
    mid = uuid.uuid4()
    assert sweeper().sweep_job_id(mid, k) != f"inbound:{mid}"
    assert sweeper().resume_job_id(mid, at(1_800_000_000)) != f"resume:{mid}"
