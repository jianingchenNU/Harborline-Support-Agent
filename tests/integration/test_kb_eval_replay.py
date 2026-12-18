"""KB eval replay (M4.4) on the dev Postgres from the committed cache: no TEI, no model.

Needs `make up` + `make migrate` (revision 0004) like test_kb_retrieval. The real `kb/` corpus
is ingested with `CachedEmbedder` in one rolled-back transaction (fakes.kb_pg.open_factory);
questions are embedded and candidates reranked from `evals/kb/cache` (real bge-m3 vectors and
real reranker scores).

Owner decisions:
- "No TEI in CI (deterministic fake embedder in unit tests; eval replay from a committed
  embedding cache keyed by model + text hash; a miss is a failure, never a skip)."
- "Eval method: dev/test split, tune on dev only, numbers/thresholds on test." "If the test
  split is below a gate, the M3 rule applies: no retuning, committed as measured, reported."
  So these tests do NOT assert that the gates pass; they assert that the replay equals the
  committed measurement, that the measurement belongs to the committed questions and
  parameters (hashes), and that every document states the same verdict.
- "Metrics are computed on kb_search's final output, after the threshold and the cap of 6."
- Owner ruling 2026-12-18: the threshold gates answer-or-abstain on the top rerank score and
  the top 6 are then returned; results carry `ranked` (the reranked candidates before the
  gate) for the ungated metrics; the frozen threshold lies inside the recorded interval and the
  recorded crowding count equals the count recomputed from the dev top scores.
- features/04 is deferred to M6; "the retrieval step of each 04 scenario passes as an M4 test":
  five tests below, from the cache, not from fakes.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from fakes.agent_api import agent_module
from fakes.embedder import REPO_ROOT, rag_module
from fakes.kb_cache import (
    CACHE_DIR,
    PARAMS_PATH,
    QUESTIONS_DIR,
    REPORTS_DIR,
    RESULTS_TEST_PATH,
    TEST_PATH,
    kb_module,
    load_questions,
    sha256_file,
)
from fakes.kb_pg import NOW, V4_PREFIX, V5_PREFIX, Factory, ingest, open_factory, real_corpus

pytestmark = pytest.mark.integration

DAP = "Under DAP, who pays import VAT in Germany?"
CLAIM_WINDOW = "What is the damage claim window?"
ANTARCTICA = "Do you ship to Antarctica research stations by drone?"
SPANISH = "¿Cuál es el plazo para reclamar mercancía dañada?"
HS_CODE = "Is HS 6912.00 correct for SKU 85123A?"
LEDGER = REPO_ROOT / "evals" / "ledger" / "ledger.jsonl"


@pytest.fixture
async def corpus() -> AsyncIterator[Factory]:
    cache = kb_module("cache").KbCache.load(CACHE_DIR)
    async with open_factory() as fac:
        await ingest(fac, real_corpus(), kb_module("cache").CachedEmbedder(cache))
        yield fac


def replay_tools() -> tuple[Any, Any, Any]:
    cache = kb_module("cache").KbCache.load(CACHE_DIR)
    return (
        kb_module("cache").CachedEmbedder(cache),
        kb_module("cache").CachedReranker(cache),
        kb_module("params").load_params(),
    )


async def run_split(fac: Factory, split: str, *, embedder: Any = None) -> list[Any]:
    emb, rr, params = replay_tools()
    async with fac() as s:
        return list(
            await kb_module("run").evaluate_split(
                s, split, embedder=embedder or emb, reranker=rr, params=params, now=NOW
            )
        )


def numbers_close(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= 1e-9


def assert_breakdown_equal(got: dict[str, Any], want: dict[str, Any]) -> None:
    assert set(got) == set(want)
    for group, row in want.items():
        assert set(got[group]) == set(row), group
        for key, value in row.items():
            assert numbers_close(got[group][key], value), (group, key, got[group][key], value)


# --- dev ------------------------------------------------------------------------------------


async def test_dev_replays_without_a_miss_and_equals_the_frozen_dev_metrics(
    corpus: Factory,
) -> None:
    results = await run_split(corpus, "dev")
    qs = load_questions("dev")
    assert [r.id for r in results] == [q["id"] for q in qs]
    assert all(r.status in ("ok", "no_match") for r in results)
    assert all(len(r.returned) <= 6 for r in results)
    all_row = kb_module("metrics").breakdown(results)["all"]
    want = json.loads(PARAMS_PATH.read_text("utf-8"))["dev_metrics"]
    for key, value in want.items():
        assert numbers_close(all_row[key], value), (key, all_row[key], value)


async def test_ranked_is_the_reranked_candidates_before_the_gate(corpus: Factory) -> None:
    results = await run_split(corpus, "dev")
    _, _, params = replay_tools()
    for r in results:
        assert len(r.ranked) == params.rerank_k, r.id
        assert len(set(r.ranked)) == len(r.ranked)
        if r.status == "ok":
            assert r.returned == r.ranked[: params.top_k], r.id
        else:
            assert r.returned == (), r.id
    assert any(r.status == "ok" for r in results)
    assert any(r.status == "no_match" for r in results)


async def dev_top_scores(fac: Factory) -> dict[str, float]:
    emb, rr, params = replay_tools()
    out: dict[str, float] = {}
    async with fac() as s:
        for q in load_questions("dev"):
            res = await rag_module("retrieval").search(
                s, q["question"], embedder=emb, reranker=rr, now=NOW, params=params
            )
            out[q["id"]] = res.candidates[0].rerank_score or 0.0
    return out


async def test_the_frozen_threshold_is_inside_the_recorded_interval_and_the_numbers_are_real(
    corpus: Factory,
) -> None:
    """The interval and the crowding count in params.json are recomputed from the dev run."""
    tune = kb_module("tune")
    params = json.loads(PARAMS_PATH.read_text("utf-8"))
    results = await run_split(corpus, "dev")
    tops = await dev_top_scores(corpus)
    facts = []
    for r in results:
        rank = next((i for i, c in enumerate(r.ranked[:6], start=1) if c in r.gold), None)
        facts.append(
            tune.DevFact(
                answerable=r.answerable,
                top_score=tops[r.id],
                gold_rank=rank,
                near_miss=r.near_miss,
            )
        )
    lo, hi = tune.threshold_interval(facts)
    assert [lo, hi] == pytest.approx(params["threshold_interval"], abs=1e-9)
    ood_tops = [tops[r.id] for r in results if not r.answerable and not r.near_miss]
    # the lowest threshold with out-of-domain abstention >= 0.90: the (m+1)-th highest top score,
    # m = n - ceil(0.9 n) allowed misses (integer arithmetic)
    allowed_misses = len(ood_tops) - -(-9 * len(ood_tops) // 10)
    assert lo == pytest.approx(sorted(ood_tops, reverse=True)[allowed_misses], abs=1e-12)
    assert params["threshold"] == pytest.approx(math.sqrt(lo * hi), rel=1e-9)  # geometric mean
    assert lo < params["threshold"] < hi
    assert params["threshold"] not in set(tops.values())
    assert (
        tune.crowding(list(tops.values()), params["threshold"], factor=1.25)
        == (params["dev_top_scores_within_factor_1_25"])
    )


async def test_the_dev_results_meet_the_dev_floors_at_the_frozen_threshold(
    corpus: Factory,
) -> None:
    """The point of the interval: the dev floors hold with the threshold that was frozen. The
    overall abstention (near-misses included) is not a requirement."""
    results = await run_split(corpus, "dev")
    row = kb_module("metrics").breakdown(results)["all"]
    floors = kb_module("tune").DEV_FLOORS
    assert floors == json.loads(PARAMS_PATH.read_text("utf-8"))["dev_floors"]
    for key, floor in floors.items():
        assert row[key] >= floor, (key, row[key], floor)
    assert row["abstention_out_of_domain"] >= kb_module("tune").DEV_OUT_OF_DOMAIN_ABSTENTION
    assert kb_module("tune").DEV_OUT_OF_DOMAIN_ABSTENTION == 0.90


async def test_results_carry_the_question_labels(corpus: Factory) -> None:
    results = await run_split(corpus, "dev")
    for r, q in zip(results, load_questions("dev"), strict=True):
        assert (r.lang, r.typo, r.answerable, r.near_miss) == (
            q["lang"], q["typo"], q["answerable"], q["near_miss"],
        )  # fmt: skip
        assert (len(r.gold) > 0) == q["answerable"]


# --- test (held out): replay equals the single committed run ---------------------------------


def committed() -> dict[str, Any]:
    return json.loads(RESULTS_TEST_PATH.read_text("utf-8"))


async def test_test_split_replay_equals_the_committed_measurement(corpus: Factory) -> None:
    results = await run_split(corpus, "test")
    assert len(results) == len(load_questions("test"))
    assert all(len(r.ranked) > 0 for r in results)
    metrics = kb_module("metrics")
    got = metrics.breakdown(results)
    assert_breakdown_equal(got, committed()["breakdown"])
    assert list(metrics.gate_failures(got["all"])) == committed()["gate_failures"]
    assert committed()["original_abstention_gate_met"] is metrics.original_abstention_gate_met(
        got["all"]
    )


def test_the_committed_measurement_belongs_to_these_questions_and_parameters() -> None:
    rec = committed()
    for key in (
        "breakdown",
        "gate_failures",
        "original_abstention_gate_met",
        "run_at",
        "test_questions_sha256",
        "params_sha256",
    ):
        assert key in rec, key
    assert rec["test_questions_sha256"] == sha256_file(TEST_PATH)
    assert rec["params_sha256"] == sha256_file(PARAMS_PATH), (
        "parameters or questions changed after the recorded test run: per the owner's rule a "
        "later change to retrieval needs a new test sample"
    )
    row = rec["breakdown"]["all"]
    assert row["n_answerable"] + row["n_unanswerable"] == len(load_questions("test"))
    want = json.loads((QUESTIONS_DIR / "split.json").read_text("utf-8"))["test"]
    assert (row["n_answerable"], row["n_unanswerable"]) == (
        want["answerable"],
        want["unanswerable"],
    )
    for group in rec["breakdown"].values():  # the ungated ranking is recorded with the rest
        for key in ("ungated@1", "ungated@3", "ungated@6"):
            assert key in group, key
        for key in (  # and the abstention by kind of unanswerable question
            "abstention_out_of_domain",
            "abstention_near_miss",
            "n_out_of_domain",
            "n_near_miss",
        ):
            assert key in group, key


def test_the_recorded_gate_failures_are_what_the_metrics_imply() -> None:
    rec = committed()
    assert rec["gate_failures"] == kb_module("metrics").gate_failures(rec["breakdown"]["all"])
    row = rec["breakdown"]["all"]
    gates = kb_module("metrics").GATES
    assert set(gates) == {"recall@6", "mrr@6", "abstention_out_of_domain"}
    assert bool(rec["gate_failures"]) == any(row[k] < v for k, v in gates.items())
    # the original overall abstention gate is recorded as a bool, and is not a gate any more
    assert isinstance(rec["original_abstention_gate_met"], bool)
    assert rec["original_abstention_gate_met"] is kb_module("metrics").original_abstention_gate_met(
        row
    )
    assert rec["original_abstention_gate_met"] == (row["abstention"] >= 0.90)


def newest_report() -> Path:
    reports = sorted(REPORTS_DIR.glob("*-kb.md"))
    assert reports, "no evals/reports/*-kb.md: run `make eval`"
    return reports[-1]


def section(md: str, pattern: str) -> str:
    parts = re.split(r"^(?=## )", md, flags=re.MULTILINE)
    found = [p for p in parts if re.match(pattern, p, re.IGNORECASE)]
    assert found, f"no section matching {pattern}"
    return found[0]


def test_the_newest_report_opens_with_the_corpus_size() -> None:
    md = newest_report().read_text("utf-8")
    lines = md.splitlines()
    assert lines[0].startswith("# ")
    first = next(line for line in lines[1:] if line.startswith("## "))
    assert re.search(r"corpus", first, re.IGNORECASE)


def test_the_newest_report_shows_the_committed_test_numbers_and_verdict() -> None:
    md = newest_report().read_text("utf-8")
    rec = committed()
    test_section = section(md, r"## [^\n]*\btest\b(?![^\n]*\bdev\b)")
    row = next(x for x in test_section.splitlines() if re.match(r"^\|\s*all\s*\|", x))
    all_row = rec["breakdown"]["all"]
    for key in ("recall@6", "mrr@6", "abstention_out_of_domain", "abstention"):
        assert f"{all_row[key]:.3f}" in row, key
    assert ("original gate, not met" in md) == (not rec["original_abstention_gate_met"])
    verdict = "FAIL" if rec["gate_failures"] else "PASS"
    other = "PASS" if verdict == "FAIL" else "FAIL"
    assert verdict in test_section
    if verdict == "PASS":
        assert other not in test_section


def test_eval_md_states_the_same_test_numbers() -> None:
    text = (REPO_ROOT / "specs" / "001-support-agent" / "eval.md").read_text("utf-8")
    all_row = committed()["breakdown"]["all"]
    # the three gated numbers (recall@6, MRR@6, out-of-domain abstention) and, beside them, the
    # overall abstention of the original gate
    for key in ("recall@6", "mrr@6", "abstention_out_of_domain", "abstention"):
        assert f"{all_row[key]:.3f}" in text, f"eval.md does not state the measured {key}"


# --- a miss fails loudly ----------------------------------------------------------------------


async def test_a_missing_question_embedding_raises_cache_miss(corpus: Factory) -> None:
    full = kb_module("cache").KbCache.load(CACHE_DIR)
    first = load_questions("dev")[0]["question"]
    partial = kb_module("cache").KbCache.empty(
        full.embedding_model, full.embedding_revision, full.rerank_model, full.rerank_revision
    )
    for chunk in (c for d in real_corpus() for c in rag_module("chunking").chunk_document(d)):
        partial.put_embedding(chunk.content, full.get_embedding(chunk.content))
    for q in load_questions("dev")[1:]:
        partial.put_embedding(q["question"], full.get_embedding(q["question"]))
    with pytest.raises(kb_module("cache").CacheMiss, match="embedding"):
        await run_split(corpus, "dev", embedder=kb_module("cache").CachedEmbedder(partial))
    assert first  # the dropped entry is the first question's


async def test_a_missing_rerank_score_raises_cache_miss(corpus: Factory) -> None:
    full = kb_module("cache").KbCache.load(CACHE_DIR)
    emb_only = kb_module("cache").KbCache.empty(
        full.embedding_model, full.embedding_revision, full.rerank_model, full.rerank_revision
    )
    for q in load_questions("dev"):
        emb_only.put_embedding(q["question"], full.get_embedding(q["question"]))
    _, _, params = replay_tools()
    async with corpus() as s:
        with pytest.raises(kb_module("cache").CacheMiss, match="rerank"):
            await kb_module("run").evaluate_split(
                s,
                "dev",
                embedder=kb_module("cache").CachedEmbedder(full),
                reranker=kb_module("cache").CachedReranker(emb_only),
                params=params,
                now=NOW,
            )


async def test_an_unavailable_status_is_raised_not_counted_as_abstention(
    corpus: Factory,
) -> None:
    from fakes.embedder import FailingEmbedder

    _, rr, params = replay_tools()
    async with corpus() as s:
        with pytest.raises(Exception, match=r"(?i)unavailable") as info:
            await kb_module("run").evaluate_split(
                s, "dev", embedder=FailingEmbedder(""), reranker=rr, params=params, now=NOW
            )
    assert not isinstance(info.value, kb_module("cache").CacheMiss)


# --- suites ------------------------------------------------------------------------------------


async def test_kb_dev_suite_reports_without_gating_and_without_cost(corpus: Factory) -> None:
    ledger_before = LEDGER.read_bytes()
    emb, rr, params = replay_tools()
    suite = agent_suites().KbDevSuite(
        session_factory=corpus, embedder=emb, reranker=rr, params=params, now=NOW
    )
    report = await suite.run()
    assert report.suite == "kb-dev"
    assert report.cases == len(load_questions("dev"))
    assert report.misses == []
    assert report.failures == []  # reported, not gated
    assert report.prompt_versions == {}
    all_row = report.metrics["breakdown"]["all"]
    want = json.loads(PARAMS_PATH.read_text("utf-8"))["dev_metrics"]
    for key, value in want.items():
        assert numbers_close(all_row[key], value), key
    assert LEDGER.read_bytes() == ledger_before


async def test_kb_test_suite_is_gated_and_reports_the_committed_verdict(corpus: Factory) -> None:
    emb, rr, params = replay_tools()
    suite = agent_suites().KbTestSuite(
        session_factory=corpus, embedder=emb, reranker=rr, params=params, now=NOW
    )
    report = await suite.run()
    assert report.suite == "kb-test"
    assert report.cases == len(load_questions("test"))
    assert report.misses == []
    assert_breakdown_equal(report.metrics["breakdown"], committed()["breakdown"])
    assert report.metrics["gate_failures"] == committed()["gate_failures"]
    assert len(report.failures) == len(committed()["gate_failures"])  # gated: one line per gate
    assert report.metrics["gate_failures"] == kb_module("metrics").gate_failures(
        report.metrics["breakdown"]["all"]
    )  # the verdict follows GATES: the overall abstention is not part of it


def agent_suites() -> Any:
    import importlib

    return importlib.import_module("evals.suites")


# --- the five feature-04 retrieval steps, from the cache ------------------------------------


def test_scenario_queries_are_constants_of_the_cache_builder() -> None:
    queries = set(kb_module("scenarios").SCENARIO_QUERIES.values())
    assert {DAP, CLAIM_WINDOW, ANTARCTICA, SPANISH, HS_CODE} <= queries


async def kb_call(fac: Factory, query: str) -> Any:
    emb, rr, params = replay_tools()
    tool = agent_module("tools.kb_search")
    async with fac() as s:
        return await tool.kb_search(
            tool.KbSearchInput(query=query, top_k=6),
            session=s,
            embedder=emb,
            reranker=rr,
            now=NOW,
            params=params,
        )


async def test_scenario_dap_returns_an_incoterms_chunk_when_the_top_score_clears_the_threshold(
    corpus: Factory,
) -> None:
    res = await kb_call(corpus, DAP)
    assert res.status == "ok"
    assert any(i.doc_id == "incoterms-guide" for i in res.results)
    # the gate is on the top score; the items after it may score lower
    assert res.results[0].score >= replay_tools()[2].threshold
    assert len(res.results) <= 6


async def test_scenario_superseded_claims_policy_is_never_returned(corpus: Factory) -> None:
    res = await kb_call(corpus, CLAIM_WINDOW)
    ids = [i.chunk_id for i in res.results]
    assert ids
    assert not [i for i in ids if i.startswith(V4_PREFIX)]
    assert [i for i in ids if i.startswith(V5_PREFIX)]


async def test_scenario_antarctica_returns_nothing(corpus: Factory) -> None:
    res = await kb_call(corpus, ANTARCTICA)
    assert res.status == "no_match"
    assert list(res.results) == []


async def test_scenario_spanish_question_returns_v5_chunks(corpus: Factory) -> None:
    res = await kb_call(corpus, SPANISH)
    ids = [i.chunk_id for i in res.results]
    assert [i for i in ids if i.startswith(V5_PREFIX)], ids


async def test_scenario_hs_code_full_text_branch_contributes_the_6912_chunk(
    corpus: Factory,
) -> None:
    emb, rr, params = replay_tools()
    async with corpus() as s:
        out = await rag_module("retrieval").search(
            s, HS_CODE, embedder=emb, reranker=rr, now=NOW, params=params
        )
    hits = [c for c in out.candidates if "6912" in c.content]
    assert hits, "no candidate mentions 6912"
    assert any(c.fts_rank is not None for c in hits)
    res = await kb_call(corpus, HS_CODE)
    names: set[str] = set(type(res).model_fields)
    for item in res.results:
        names |= set(type(item).model_fields)
    assert not {n for n in names if re.search(r"sku|price|product|stock|inventory", n)}
