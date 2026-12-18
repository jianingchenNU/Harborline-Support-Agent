"""`python -m evals.kb.report [--record-test]`: replay the KB suites from the cache and write
`evals/reports/<UTC date>-kb.md` (M4.4). No TEI, no chat model; the database is not changed.

- `kb-dev` is always replayed (reported, not gated).
- `kb-test` is replayed only when `evals/kb/results/test.json` exists; the replay must equal
  that committed measurement.
- `--record-test` runs the held-out split ONCE and writes `results/test.json`; it refuses when
  the file exists. Whatever it measures is committed as measured: no retuning afterwards.
- The M4 gates (owner ruling 2026-12-18) are recall@6, MRR@6 and the abstention on
  out-of-domain questions; `results/test.json` also records `original_abstention_gate_met`
  (the overall abstention against 0.90), which is reported and is not a gate.

The report shows the ids of questions that went wrong, never question text.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.base import SuiteReport
from evals.kb.cache import MAX_CACHE_BYTES, CachedEmbedder, CachedReranker, CacheMiss, KbCache
from evals.kb.metrics import original_abstention_gate_met
from evals.kb.params import PARAMS_PATH, load_params, load_tuning
from evals.kb.run import (
    CACHE_DIR,
    EVAL_NOW,
    QUESTIONS_DIR,
    REPORTS_DIR,
    RESULTS_TEST_PATH,
    KbEvalUnavailable,
    corpus_stats,
    render_report,
    rolled_back_kb,
)
from evals.suites import KbDevSuite, KbTestSuite

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _same(a: Mapping[str, Mapping[str, Any]], b: Mapping[str, Mapping[str, Any]]) -> bool:
    def close(x: Any, y: Any) -> bool:
        if x is None or y is None:
            return x is None and y is None
        return abs(float(x) - float(y)) <= 1e-9

    return set(a) == set(b) and all(
        set(a[g]) == set(b[g]) and all(close(a[g][k], b[g][k]) for k in b[g]) for g in b
    )


async def _replay(cache: KbCache, *, with_test: bool) -> list[SuiteReport]:
    embedder, reranker, params = CachedEmbedder(cache), CachedReranker(cache), load_params()
    reports: list[SuiteReport] = []
    async with rolled_back_kb(embedder) as factory:
        for suite_class in (KbDevSuite, KbTestSuite) if with_test else (KbDevSuite,):
            suite = suite_class(
                session_factory=factory,
                embedder=embedder,
                reranker=reranker,
                params=params,
                now=EVAL_NOW,
            )
            reports.append(await suite.run())
    return reports


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals.kb.report",
        description="Replay the KB retrieval suites from the committed cache (no TEI, no"
        " chat model) and write the Markdown report.",
    )
    parser.add_argument(
        "--record-test",
        action="store_true",
        help="run the held-out split once and write evals/kb/results/test.json (refused when"
        " the file exists)",
    )
    parser.add_argument("--report", type=Path, help="report path (default: <UTC date>-kb.md)")
    parser.add_argument("--cache-dir", type=Path, default=CACHE_DIR)
    args = parser.parse_args(argv)
    record: bool = args.record_test
    cache_dir: Path = args.cache_dir
    report_path: Path = args.report or REPORTS_DIR / f"{datetime.now(UTC):%Y-%m-%d}-kb.md"

    recorded = RESULTS_TEST_PATH.exists()
    if record and recorded:
        print(
            f"kb report: {RESULTS_TEST_PATH} exists: the held-out split is run once; its result"
            " is committed as measured",
            file=sys.stderr,
        )
        return EXIT_USAGE
    for needed, hint in (
        (cache_dir / "meta.json", "make kb-cache"),
        (PARAMS_PATH, "evals.kb.tune"),
    ):
        if not needed.is_file():
            print(f"kb report: {needed} is missing (run `{hint}`)", file=sys.stderr)
            return EXIT_FAILED

    cache = KbCache.load(cache_dir)
    size = cache.size_bytes(cache_dir)
    if size > MAX_CACHE_BYTES:
        print(f"kb report: the cache is {size} bytes, limit {MAX_CACHE_BYTES}", file=sys.stderr)
        return EXIT_FAILED
    try:
        reports = asyncio.run(_replay(cache, with_test=record or recorded))
    except (CacheMiss, KbEvalUnavailable) as exc:
        # The message of a miss starts a text; print its kind only.
        kind = "cache miss" if isinstance(exc, CacheMiss) else "unavailable"
        detail = str(exc).split(":", 1)[0] if isinstance(exc, CacheMiss) else str(exc)
        print(f"kb report: {kind}: {detail} (run `make kb-cache`)", file=sys.stderr)
        return EXIT_FAILED

    by_name = {r.suite: r for r in reports}
    split: dict[str, Mapping[str, Mapping[str, Any]]] = {}
    green = True
    test = by_name.get("kb-test")
    if test is not None:
        split["test"] = test.metrics["breakdown"]
        if record:
            RESULTS_TEST_PATH.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "breakdown": test.metrics["breakdown"],
                "gate_failures": test.metrics["gate_failures"],
                "original_abstention_gate_met": original_abstention_gate_met(
                    test.metrics["breakdown"]["all"]
                ),
                "run_at": _utc_now(),
                "test_questions_sha256": _sha256(QUESTIONS_DIR / "test.jsonl"),
                "params_sha256": _sha256(PARAMS_PATH),
                "embedding_revision": cache.embedding_revision,
                "rerank_revision": cache.rerank_revision,
            }
            RESULTS_TEST_PATH.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", "utf-8")
            print(f"wrote {RESULTS_TEST_PATH}")
        else:
            committed: dict[str, Any] = json.loads(RESULTS_TEST_PATH.read_text("utf-8"))
            if not _same(test.metrics["breakdown"], committed["breakdown"]):
                print(
                    "kb report: the replay of kb-test differs from the committed measurement"
                    f" in {RESULTS_TEST_PATH}",
                    file=sys.stderr,
                )
                green = False
    split["dev"] = by_name["kb-dev"].metrics["breakdown"]

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        render_report(
            split,
            corpus_stats(cache_dir=cache_dir),
            load_params(),
            cache.meta(),
            tuning=load_tuning(),
        ),
        "utf-8",
    )
    print(f"wrote {report_path}")
    for r in reports:
        print(
            f"{r.suite}: {r.passed}/{r.cases} questions as expected,"
            f" {len(r.failures)} gate(s) missed"
        )
        for failure in r.failures:
            print(f"  gate: {failure}", file=sys.stderr)
        green = green and not r.failures
    return EXIT_OK if green else EXIT_FAILED


__all__ = ["main"]

if __name__ == "__main__":
    raise SystemExit(main())
