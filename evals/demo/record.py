"""Recording the demo cassettes on the host through the worker's own wiring (M6.4, lead ruling).

The containers of `make demo` replay committed cassettes (MODEL_MODE=replay, no key). They are
recorded here: `make test-live SUITE=demo` (= `python -m evals.run --suite demo --record`) runs
an in-process arq worker on the host, built by `worker.main.start` with a recording cassette
router (`agent.llm.router.cassette_router`, the router the container replays with) and the demo
clock, against the running demo stack (api, commerce-mcp with the fake ERP and the same fixed
clock, Postgres, Valkey, Mailpit). The container worker must be stopped first: the recorder
consumes the same queue. Each job runs in `case_context("demo", <case>)`, the case read from the
message's Message-ID (`case_id_of`), so the cassettes carry the case ids.

Pure parts (tested without a stack): `demo_clock`, `case_id_of`, `run_cases`, `fingerprint`,
`write_recorded`, `refusals`, `execute`/`main` with injected probes and runner. `StackRunner` and
`HostProbes` are the collaborators of a real recording.

`evals/demo/recorded.json` (written by a recording) holds the fingerprint of the typed tool results
the demo reads before its run (`fingerprint_reads`: each case's order as its buyer, the EUR/USD
rate), the clock and the case ids; the driver compares it with what the containers answer now
(`evals.demo.driver.check_recorded`): a drift means the recorded requests no longer match.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

from agent.llm.cassette import case_context
from common.config import Settings, get_settings
from evals.demo.driver import (
    CASES_PATH,
    DEMO_DATABASE,
    DEMO_DIR,
    SEED_DIR,
    database_problem,
    load_cases,
    preflight,
    redact,
)

if TYPE_CHECKING:
    from agent.llm.router import ModelRouter

SUITE = "demo"
RECORDED_PATH = DEMO_DIR / "recorded.json"
SEARCH_DIR = DEMO_DIR / "search"  # the searches of the four mails, for the public demo
REPO_ROOT = DEMO_DIR.parents[1]
EXIT_OK, EXIT_MISSES, EXIT_REFUSED, EXIT_NO_KEY = 0, 1, 2, 3
EXIT_FAILED_OUTCOMES = 1  # M6.4: a demo outcome not as expected (like a miss: the run failed)
OK_MARK = " [ok]"
# M8.0b: the emails the agent answers with nothing; the recorder also asks for a draft for them, so
# that "Draft with AI" (without an instruction) has a recorded answer in `make demo-ui`
DRAFTED_CASES = ("demo-3", "demo-4")
HINT = "re-record with make test-live SUITE=demo"
# arq: `Worker.health_check_key` = queue name + `arq.constants.health_check_key_suffix`
# (".venv/.../arq/constants.py: default_queue_name 'arq:queue', suffix ':health-check'"); a
# running worker refreshes it every `health_check_interval` (30 s for ours) with an expiry.
HEALTH_CHECK_KEY = "arq:queue:health-check"
DEMO_SUPERVISOR = "demo-supervisor@harborline.example"  # the Makefile's DEMO_SUPERVISOR
# The host addresses of the compose services (their published ports' compose defaults), used
# when the host settings name none: the recorder runs where `make demo` runs.
HOST_MCP_URL = "http://127.0.0.1:18090/mcp"
HOST_SMTP = ("127.0.0.1", 11025)
HOST_TEI_EMBED = "http://127.0.0.1:18081"
HOST_TEI_RERANK = "http://127.0.0.1:18082"
HOST_API_URL = "http://127.0.0.1:18000"
HOST_MAILPIT_URL = "http://127.0.0.1:18025"

_MESSAGE_ID = re.compile(r"<?(demo-[0-9]+)(?:-[A-Za-z0-9]+)?@[^>\s]+>?")


# --- the clock and the case context ----------------------------------------------------------
def demo_clock(path: Path = CASES_PATH) -> datetime:
    """The aware-UTC "clock" of the demo case file (equal to the fixed clock `make demo` sets)."""
    raw = json.loads(path.read_text(encoding="utf-8"))["clock"]
    value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"the demo clock {raw!r} has no time zone")
    return value.astimezone(UTC)


def case_id_of(message_id: str) -> str:
    """ "<demo-2@host>" (or the driver's "<demo-2-<run>@host>") -> "demo-2"."""
    m = _MESSAGE_ID.fullmatch(message_id.strip())
    if m is None:
        raise ValueError("not a demo Message-ID")
    return m.group(1)


async def run_cases(
    cases: Sequence[Mapping[str, Any]],
    run_job: Callable[[Mapping[str, Any]], Awaitable[None]],
) -> None:
    """Each case in order, its job inside `case_context("demo", <its id>)`."""
    for case in cases:
        with case_context(SUITE, str(case["id"])):
            await run_job(case)


# --- the fingerprint -------------------------------------------------------------------------
def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def fingerprint(results: Sequence[Mapping[str, Any]]) -> str:
    """sha256 hex of the canonical JSON of the typed tool results, ordered by (tool, canonical
    arguments) (a stable sort: equal keys keep their order)."""
    ordered = sorted(results, key=lambda r: (str(r.get("tool")), _canonical(r.get("arguments"))))
    return hashlib.sha256(_canonical(list(ordered)).encode("ascii")).hexdigest()


def write_recorded(
    path: Path, *, fingerprint: str, clock: datetime, case_ids: Sequence[str]
) -> None:
    doc = {
        "fingerprint": fingerprint,
        "clock": clock.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "case_ids": list(case_ids),
        "suite": SUITE,
    }
    path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")


# --- preflight -------------------------------------------------------------------------------
class Probes(Protocol):
    def current_database(self) -> str: ...
    def worker_alive(self) -> bool: ...
    def fx_as_of(self) -> date: ...
    def claims_for_order(self, so_no: str) -> int: ...


@dataclass(frozen=True)
class RunResult:
    misses: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    tool_results: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    # M6.4: case id -> the driver's outcome line of the case (`outcome_lines`; ends " [ok]" when
    # the outcome is as expected). A case with no line did not report an outcome: a failure.
    outcomes: dict[str, str] = field(default_factory=dict[str, str])

    def failed_outcomes(self, case_ids: Sequence[str]) -> dict[str, str]:
        """case id -> why its outcome failed (its line, or "no outcome"), in case order."""
        failed: dict[str, str] = {}
        for case_id in case_ids:
            line = self.outcomes.get(case_id)
            if line is None:
                failed[case_id] = f"{case_id}: no outcome reported"
            elif not line.endswith(OK_MARK):
                failed[case_id] = f"{case_id}: {line}"
        return failed


def _default(name: str) -> str:
    return str(Settings.model_fields[name].default)


def _probe[T](what: str, read: Callable[[], T]) -> tuple[T | None, str | None]:
    try:
        return read(), None
    except Exception as exc:  # a probe that cannot answer is a refusal, never a pass
        return None, f"could not read {what} ({type(exc).__name__}): is the demo stack up?"


def refusals(
    settings: Settings,
    *,
    model_ids: Mapping[str, str],
    probes: Probes,
    cases: Sequence[Mapping[str, Any]] | None = None,
    seed_dir: Path = SEED_DIR,
) -> list[str]:
    """Every reason the recording must not start (empty: go), before the first post. Ids,
    dates and order numbers only: never a credential. The driver's `preflight` against the
    seed comes first (M6.4: as `make demo` refuses)."""
    del settings  # the model ids are compared with the Settings defaults the containers use
    cases = list(cases) if cases is not None else load_cases()
    out: list[str] = list(preflight(cases, seed_dir))
    # M6.4, owner ruling 2026-12-21: the demo runs on its own database (scripts/demo_db.py run)
    name, problem = _probe("the database name", probes.current_database)
    if problem:
        out.append(f"{problem} (the recording runs on {DEMO_DATABASE} only)")
    else:
        wrong = database_problem(str(name))
        if wrong:
            out.append(wrong)
    for role, name in (("fast", "model_fast"), ("reasoning", "model_reasoning")):
        want = _default(name)
        if model_ids.get(role) != want:
            out.append(
                f"the {role} model is {model_ids.get(role)}, not the Settings default {want} "
                "the containers replay with: unset MODEL_FAST / MODEL_REASONING for the recording"
            )
    alive, problem = _probe("the arq health-check key", probes.worker_alive)
    if problem:
        out.append(problem)
    elif alive:
        out.append(
            "another worker is consuming the queue (arq health-check key present): stop the "
            "worker container first (docker compose stop worker); the recorder is the worker"
        )
    clock = demo_clock()
    as_of, problem = _probe("commerce-mcp get_fx_rate", probes.fx_as_of)
    if problem:
        out.append(problem)
    elif as_of != clock.date():
        out.append(
            f"commerce-mcp answers get_fx_rate as of {as_of}, the demo clock is "
            f"{clock.date().isoformat()}: recreate commerce-mcp with the demo clock (make demo)"
        )
    demo2 = next((c for c in cases if c["id"] == "demo-2"), None)
    if demo2 is not None:
        so_no = str(demo2["seed"]["so_no"])
        count, problem = _probe("commerce-mcp get_claims", lambda: probes.claims_for_order(so_no))
        if problem:
            out.append(problem)
        elif count:
            out.append(
                f"order {so_no} already has {count} claim(s) on commerce-mcp's fake ERP: "
                "recreate commerce-mcp (a fresh fake ERP) before recording"
            )
    return [redact(x) for x in out]


# --- one run ---------------------------------------------------------------------------------
Runner = Callable[..., Awaitable[RunResult]]


async def execute(
    settings: Settings,
    *,
    record: bool,
    probes: Probes,
    runner: Runner,
    recorded_path: Path,
    out: Callable[[str], None],
    seed_dir: Path = SEED_DIR,
) -> tuple[int, RunResult | None]:
    """Preflight, run, report: the code and the run's result (None when refused)."""
    cases = load_cases()
    model_ids = {"fast": settings.model_fast, "reasoning": settings.model_reasoning}
    problems = refusals(
        settings, model_ids=model_ids, probes=probes, cases=cases, seed_dir=seed_dir
    )
    if problems:
        for problem in problems:
            out(f"refused: {problem}")
        return EXIT_REFUSED, None
    clock = demo_clock()
    result = await runner(cases, record=record, clock=clock)
    if result.misses:
        for case_id, what in result.misses.items():
            out(redact(f"{case_id}: cassette miss in replay ({', '.join(what)}); {HINT}"))
        return EXIT_MISSES, result
    failed = result.failed_outcomes([str(c["id"]) for c in cases])
    if failed:  # the ledger and the cassettes stay; recorded.json is not written
        for line in failed.values():
            out(redact(f"outcome failed: {line}"))
        out(f"demo: {len(failed)} of {len(cases)} outcomes not as expected; nothing accepted")
        return EXIT_FAILED_OUTCOMES, result
    if record:
        case_ids = [str(c["id"]) for c in cases]
        write_recorded(
            recorded_path,
            fingerprint=fingerprint(result.tool_results),
            clock=clock,
            case_ids=case_ids,
        )
        out(f"demo: {len(case_ids)} cases recorded; {recorded_path.name} written")
    else:
        out("demo: replay on the host found every cassette")
    return EXIT_OK, result


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    probes: Probes | None = None,
    runner: Runner | None = None,
    recorded_path: Path | None = None,
    out: Callable[[str], None] = print,
    seed_dir: Path | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.demo.record", allow_abbrev=False)
    parser.add_argument("--record", action="store_true", help="record (needs the API key)")
    parser.add_argument("--report", type=Path, help="accepted; the report is evals.run's")
    args = parser.parse_args(argv)
    record: bool = args.record
    cfg = settings if settings is not None else get_settings()
    key = cfg.anthropic_api_key
    if record and (key is None or not key.get_secret_value()):
        out("refused: --record needs ANTHROPIC_API_KEY (placed by the owner)")
        return EXIT_NO_KEY
    if runner is None:  # the ledger, the router and the report are evals.run's
        from evals.run import main as run_main

        forwarded = ["--suite", SUITE] + (["--record"] if record else [])
        if args.report is not None:
            forwarded += ["--report", str(args.report)]
        return run_main(forwarded, settings=cfg)
    code, _result = asyncio.run(
        execute(
            cfg,
            record=record,
            probes=probes if probes is not None else HostProbes(cfg),
            runner=runner,
            recorded_path=recorded_path if recorded_path is not None else RECORDED_PATH,
            out=out,
            seed_dir=seed_dir if seed_dir is not None else SEED_DIR,
        )
    )
    return code


# --- the collaborators of a real run (the running demo stack) ----------------------------------
def _sync[T](coro_factory: Callable[[], Awaitable[T]]) -> T:
    """Run a coroutine to completion from sync code, also inside a running event loop."""

    async def run() -> T:
        return await coro_factory()

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, run()).result()  # type: ignore[arg-type]


def _meta(buyer: str) -> dict[str, Any]:
    return {"ticket_id": "demo-recorder", "sender_verified": True, "acting_buyer_id": buyer}


async def _read(call: Any, name: str, arguments: dict[str, Any], buyer: str) -> dict[str, Any]:
    result = await call(name, arguments, meta=_meta(buyer))
    content = getattr(result, "structured_content", None) or getattr(
        result, "structuredContent", None
    )
    if getattr(result, "is_error", False) or getattr(result, "isError", False):
        raise RuntimeError(f"{name} answered an error")
    return dict(content or {})


FX_TO = "USD"


def claim_fx(cases: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """The FX pair the claim case (demo-2) reads: its order's currency (the case seed's
    `currency`) to USD."""
    seed: Mapping[str, Any] = next(c for c in cases if c["id"] == "demo-2")["seed"]
    return {"from": str(seed["currency"]), "to": FX_TO}


async def fingerprint_reads(call: Any, cases: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The typed tool results the demo depends on, as the stack answers them now: each case's
    order (as its buyer) and the rate of demo-2's order currency to USD (as the demo-2 buyer)."""
    results: list[dict[str, Any]] = []
    for case in cases:
        buyer, po_no = str(case["buyer"]), str(case["seed"]["po_no"])
        args = {"ref": po_no}
        results.append(
            {
                "tool": "get_order",
                "arguments": {**args, "buyer": buyer},
                "result": await _read(call, "get_order", args, buyer),
            }
        )
    buyer = str(next(c for c in cases if c["id"] == "demo-2")["buyer"])
    fx = claim_fx(cases)
    results.append(
        {
            "tool": "get_fx_rate",
            "arguments": fx,
            "result": await _read(call, "get_fx_rate", fx, buyer),
        }
    )
    return results


def mcp_caller(settings: Settings) -> Any:
    from agent.tools.mcp_http import McpHttpToolCaller

    return McpHttpToolCaller(settings.mcp_url or HOST_MCP_URL, settings.mcp_service_token)


class HostProbes:
    """The preflight's reads of the running stack, from the host."""

    def __init__(
        self, settings: Settings, cases: Sequence[Mapping[str, Any]] | None = None
    ) -> None:
        self._settings = settings
        self._cases = list(cases) if cases is not None else load_cases()

    def worker_alive(self) -> bool:
        import redis

        client = redis.Redis.from_url(self._settings.valkey_url.get_secret_value())
        try:
            return bool(client.exists(HEALTH_CHECK_KEY))
        finally:
            client.close()

    def _buyer_of(self, so_no: str | None = None) -> str:
        for case in self._cases:
            if so_no is None and case["id"] == "demo-2":
                return str(case["buyer"])
            if so_no is not None and case["seed"]["so_no"] == so_no:
                return str(case["buyer"])
        raise LookupError(so_no or "demo-2")

    def current_database(self) -> str:
        from evals.demo.driver import DemoDatabase

        db = DemoDatabase(self._settings.database_url.get_secret_value())
        return _sync(lambda: asyncio.to_thread(db.current_database))

    def fx_as_of(self) -> date:
        call = mcp_caller(self._settings)
        fx = claim_fx(self._cases)
        content = _sync(lambda: _read(call, "get_fx_rate", fx, self._buyer_of()))
        return date.fromisoformat(str(content["as_of"])[:10])

    def claims_for_order(self, so_no: str) -> int:
        call = mcp_caller(self._settings)
        content = _sync(lambda: _read(call, "get_claims", {"so_no": so_no}, self._buyer_of(so_no)))
        return len(content.get("claims") or [])


def recorder_settings(settings: Settings) -> Settings:
    """The compose worker's settings as the host reaches the services: the published addresses
    where the host settings name none, the compose worker's mail relay (Mailpit) and no fixed
    clock (the recorder passes the demo clock itself)."""
    return settings.model_copy(
        update={
            "mcp_url": settings.mcp_url or HOST_MCP_URL,
            "smtp_host": HOST_SMTP[0],
            "smtp_port": HOST_SMTP[1],
            "tei_embed_url": settings.tei_embed_url or HOST_TEI_EMBED,
            "tei_rerank_url": settings.tei_rerank_url or HOST_TEI_RERANK,
            "approval_signing_key_file": None,  # the worker never holds it
            "fixed_now": None,
        }
    )


def issue_demo_credential() -> str:
    """A one-day token of the demo supervisor (created by `make demo`), as `make demo` issues it;
    kept in memory only."""
    done = subprocess.run(  # noqa: S603  # fixed argv: this interpreter, the repo's script
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "users.py"),
            "issue-token",
            "--email",
            DEMO_SUPERVISOR,
            "--label",
            "demo-record",
            "--days",
            "1",
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=REPO_ROOT,
    )
    lines = done.stdout.strip().splitlines()
    if done.returncode != 0 or not lines:
        raise RuntimeError(
            f"could not issue a token for {DEMO_SUPERVISOR} (run make demo once to create it)"
        )
    return lines[-1].strip()


class StackRunner:
    """The in-process arq worker over the running demo stack: `worker.main.start` with the
    router and the demo clock, the api's webhook to post, the decision API to approve."""

    def __init__(
        self,
        settings: Settings,
        models: ModelRouter,
        *,
        out: Callable[[str], None] = print,
        api_url: str = HOST_API_URL,
        mailpit_url: str = HOST_MAILPIT_URL,
    ) -> None:
        self._settings = settings
        self._models = models
        self._out = out
        self._api_url = api_url
        self._mailpit_url = mailpit_url
        self._searches: Any = None

    def _search(self, settings: Settings) -> Any:
        """The two search models; what they answer is kept for the public demo (M9.1)."""
        import httpx

        from rag.embedding import TeiEmbedder
        from rag.rerank import TeiReranker
        from rag.search_cache import KbCache, RecordingEmbedder, RecordingReranker

        embed, rerank = str(settings.tei_embed_url), str(settings.tei_rerank_url)
        revisions = [str(httpx.get(f"{u}/info").json()["model_sha"]) for u in (embed, rerank)]
        cache = KbCache.empty(
            settings.embedding_model, revisions[0], settings.rerank_model, revisions[1]
        )
        self._searches = cache
        return (
            RecordingEmbedder(TeiEmbedder(embed, settings.embedding_model), cache),
            RecordingReranker(TeiReranker(rerank, settings.rerank_model), cache),
        )

    def _worker(self, clock: datetime) -> Any:
        from uuid import UUID

        from arq.connections import RedisSettings
        from arq.worker import Worker, func, get_kwargs
        from sqlalchemy import select

        from common.approvals.models import ApprovalRequest, DraftSuggestion
        from common.tickets.models import Message
        from common.time import utcnow
        from worker import main as wm

        settings = recorder_settings(self._settings)
        models = self._models

        async def case_of(ctx: dict[str, Any], message_uuid: UUID) -> str:
            async with ctx["session_factory"]() as session:
                header = (
                    await session.execute(
                        select(Message.message_id).where(Message.id == message_uuid)
                    )
                ).scalar_one()
            return case_id_of(str(header))

        async def inbound(ctx: dict[str, Any], message_id: str) -> str:
            with case_context(SUITE, await case_of(ctx, UUID(message_id))):
                return await wm.process_inbound_message(ctx, message_id)

        async def resume(ctx: dict[str, Any], approval_id: str) -> str:
            async with ctx["session_factory"]() as session:
                message_uuid = (
                    await session.execute(
                        select(ApprovalRequest.message_id).where(
                            ApprovalRequest.id == UUID(approval_id)
                        )
                    )
                ).scalar_one()
            with case_context(SUITE, await case_of(ctx, message_uuid)):
                return await wm.resume_approval(ctx, approval_id)

        async def suggest(ctx: dict[str, Any], request_id: str) -> str:
            async with ctx["session_factory"]() as session:
                row = await session.get_one(DraftSuggestion, UUID(request_id))
            with case_context(SUITE, await case_of(ctx, row.message_id)):
                return await wm.write_draft_suggestion(ctx, request_id)

        async def startup(ctx: dict[str, Any]) -> None:
            # the demo clock for the run; the real clock for the reply rate window (M6.4)
            await wm.start(
                ctx,
                settings,
                models=models,
                clock=lambda: clock,
                wall_clock=utcnow,
                search=self._search(settings),
            )

        kwargs: dict[str, Any] = {
            k: v
            for k, v in get_kwargs(cast(Any, wm.WorkerSettings)).items()
            if k not in ("functions", "cron_jobs", "on_startup", "redis_settings")
        }  # the worker's own job settings (tries, timeouts, health check, after_job_end)
        return Worker(
            **kwargs,
            functions=[
                func(inbound, name="process_inbound_message"),
                func(resume, name="resume_approval"),
                func(suggest, name="write_draft_suggestion"),
            ],
            on_startup=startup,
            redis_settings=RedisSettings.from_dsn(settings.valkey_url.get_secret_value()),
            handle_signals=False,
        )

    async def __call__(
        self, cases: Sequence[Mapping[str, Any]], *, record: bool, clock: datetime
    ) -> RunResult:
        from evals.demo.driver import (
            DemoDatabase,
            DraftAsker,
            MailpitMailbox,
            PatApprover,
            WebhookPoster,
            run_demo,
        )

        # the router decides (record or replay); the run is the same, only a model-unavailable
        # outcome is described differently (a cassette miss is a replay notion)
        tool_results = await fingerprint_reads(mcp_caller(self._settings), cases)
        secret = self._settings.email_webhook_secret
        if secret is None:
            raise RuntimeError("EMAIL_WEBHOOK_SECRET is not set on the host")
        credential = await asyncio.to_thread(issue_demo_credential)
        poster = WebhookPoster(self._api_url, secret.get_secret_value(), clock=lambda: clock)
        db = DemoDatabase(self._settings.database_url.get_secret_value())
        mail = MailpitMailbox(self._mailpit_url)
        approver = PatApprover(self._api_url, credential)
        asker = DraftAsker(self._api_url, credential)
        worker = self._worker(clock)
        task = asyncio.create_task(worker.async_run())

        outcomes: dict[str, str] = {}

        async def job(case: Mapping[str, Any]) -> None:
            lines: list[str] = []
            posted: list[str] = []

            def post(email: Mapping[str, Any]) -> str:
                posted.append(poster(email))
                return posted[-1]

            def out(line: str) -> None:
                lines.append(line)
                self._out(line)

            await asyncio.to_thread(
                run_demo,
                [case],
                post=post,
                db=db,
                mail=mail,
                approver=approver,
                out=out,
                replay=not record,
            )
            # the case's outcome line (`outcome_lines`: the last line run_demo prints)
            if lines:
                outcomes[str(case["id"])] = lines[-1]
            if case["id"] in DRAFTED_CASES and lines and lines[-1].endswith(OK_MARK):
                ticket = await asyncio.to_thread(db.ticket_of, posted[0])
                reason = await asyncio.to_thread(asker.ask, ticket)
                line = f"{case['id']}: requested draft"
                self._out(f"{line} ready" if reason is None else f"{line} failed ({reason})")
                if reason is not None:
                    outcomes[str(case["id"])] = f"{line} failed ({reason})"

        try:
            await run_cases(cases, job)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):  # stopping, then closing
                await task
            await worker.close()
        if self._searches is not None:
            self._searches.save(SEARCH_DIR)
        misses: dict[str, list[str]] = {}
        built: Callable[[], list[Any]] | None = getattr(self._models, "built", None)
        models: list[Any] = built() if built is not None else []
        for model in models:
            for case_id in getattr(model, "misses", []) or []:
                misses.setdefault(str(case_id), []).append(str(getattr(model, "model_id", "?")))
        return RunResult(misses=misses, tool_results=tool_results, outcomes=outcomes)


__all__ = [
    "HEALTH_CHECK_KEY",
    "RECORDED_PATH",
    "HostProbes",
    "Probes",
    "RunResult",
    "StackRunner",
    "case_id_of",
    "demo_clock",
    "execute",
    "fingerprint",
    "fingerprint_reads",
    "main",
    "refusals",
    "run_cases",
    "write_recorded",
]

if __name__ == "__main__":
    raise SystemExit(main())
