# ruff: noqa: PT018
"""M5.6: the cron registration and what the cron code may touch (m5b-plan §7.1, §2.8, §9).

Owner decisions (quoted): mandate "no real money path, never unauthenticated"; ruling C "no token
in checkpoints or logs"; D-NOMODEL "no model call in M5b; templated reply only".

arq facts (researcher, plan ARQ1-ARQ3): cron jobs get a unique id per run, `enqueue_job(_job_id)`
dedupes only while the job or its result key exists, so correctness never rests on arq's dedupe
(the integration tests run overlapping invocations); a cron job is never `Retry`ed
(`max_tries` 1).
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any

import pytest

WORKER_SRC = Path(__file__).resolve().parents[3] / "apps" / "worker" / "src" / "worker"
AGENT = Path(__file__).resolve().parents[3] / "packages" / "agent" / "src" / "agent"
TEMPLATE = AGENT / "templates" / "holding_reply.md"  # plan §7.3: a fixed template, not a prompt


def settings() -> Any:
    return importlib.import_module("worker.main").WorkerSettings


def sla_job() -> Any:
    jobs = [j for j in getattr(settings(), "cron_jobs", []) if j.name == "approval_sla"]
    assert len(jobs) == 1, "WorkerSettings.cron_jobs has no cron job named 'approval_sla'"
    return jobs[0]


def test_the_job_is_a_cron_every_minute_that_also_runs_at_startup() -> None:
    job = sla_job()
    assert job.coroutine.__name__ == "approval_sla_tick"
    assert job.minute == set(range(60))
    assert job.run_at_startup is True
    assert job.unique is True
    assert job.max_tries == 1  # never Retry: the next minute is the retry
    assert job.timeout_s == 50  # shorter than the period


def test_the_cron_job_is_not_one_of_the_message_jobs() -> None:
    names = {f.__name__ if callable(f) else f.name for f in settings().functions}
    assert {"process_inbound_message", "resume_approval"} <= names
    assert settings().max_tries == 20  # unchanged for the message jobs


def test_the_worker_code_never_touches_decisions_tokens_or_personal_access_tokens() -> None:
    text = "\n".join(p.read_text() for p in sorted(WORKER_SRC.glob("*.py")))
    assert not re.search(r"\bapproval_decisions\b", text)
    assert not re.search(r"\bapproval_tokens\b(?!_ready)", text)
    assert "personal_access_tokens" not in text
    assert "approval_signing_key" not in text.replace("approval_signing_key_file", "")


def test_the_holding_reply_template_is_a_versioned_file_without_amounts_or_placeholders() -> None:
    assert TEMPLATE.exists(), "packages/agent/src/agent/templates/holding_reply.md"
    assert not (AGENT / "prompts" / "holding_reply.md").exists()  # not a model prompt
    first, _, rest = TEMPLATE.read_text(encoding="utf-8").partition("\n")
    assert re.fullmatch(r"<!--\s*version:\s*\S.*-->", first.strip()), "version header"
    assert rest.strip()
    assert not re.search(r"[$\u20ac]|\b(EUR|USD)\b", rest)
    assert not re.search(r"\b\d{3,}\b", rest)  # no figures: amounts, order numbers, dates
    assert "{" not in rest and "}" not in rest  # no placeholders: the text never varies


def test_the_loader_returns_the_file_text_and_its_version() -> None:
    template = importlib.import_module("agent.templates").load_template("holding_reply")
    header, _, body = TEMPLATE.read_text(encoding="utf-8").partition("\n")
    assert template.name == "holding_reply"
    assert template.text == body.strip()
    assert template.version in header


def test_a_missing_template_or_header_is_a_programming_error() -> None:
    load = importlib.import_module("agent.templates").load_template
    with pytest.raises((FileNotFoundError, OSError, ValueError)):
        load("no_such_template")


def test_no_model_is_reachable_from_the_cron_code() -> None:
    sla_modules = [
        p
        for p in sorted(WORKER_SRC.glob("*.py"))
        if p.name not in {"main.py", "__main__.py", "__init__.py"}
    ]
    for path in sla_modules:
        text = path.read_text()
        assert "agent.llm" not in text, path.name
        assert "ChatModel" not in text, path.name


def test_start_up_hands_the_setting_to_the_job_through_the_context() -> None:
    source = (WORKER_SRC / "main.py").read_text()
    assert "approval_sla_cron_enabled" in source and "approval_sla_enabled" in source
    tick = (WORKER_SRC / "sla.py").read_text()
    assert "approval_sla_enabled" in tick
