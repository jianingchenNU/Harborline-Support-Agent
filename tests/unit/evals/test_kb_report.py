"""KB eval report, corpus statistics, suites and CLI entry points (M4.4).

Owner decisions: "the eval report opens with the corpus size (documents, sections, tokens); and
it reports recall@1 and recall@3 beside recall@6. The gates in eval.md stay as they are." and
"Expected live spend is zero: nothing in M4.4 calls a chat model; the ledger gets no M4 line."
Owner ruling 2026-12-18: "Report, beside the gated metrics on kb_search's final output: the
ungated ranking (correct section in top 1 / top 3 / top 6 before any threshold) and the gate's
own accuracy (abstention on unanswerable, false abstention on answerable), for dev and test." and
"report the interval of thresholds that meets all gates on dev ... and report how many dev top
scores lie within +-0.0005 of it" (replaced by the closing ruling: "Report both edges and the
dev scores within a factor of 1.25 of the chosen value", the threshold being "the geometric mean
of the two edges"): the report states the interval, the chosen threshold and
that count (`render_report(..., tuning=...)`, where `tuning` holds `threshold_interval` and
`dev_top_scores_within_factor_1_25` as in params.json).

Owner ruling 2026-12-18: "M4 gates on the test split: recall@6 >= 0.90 and MRR@6 >= 0.70 on
answerable questions; abstention >= 0.90 on out-of-domain questions. The original overall
abstention figure is still reported, labelled "original gate, not met" if so." and "near-miss:
reported at M4, no gate. Deciding them needs reading comprehension, which is the M6 grounding
guard's job." So every table shows the out-of-domain abstention (gated on test), the near-miss
abstention ("no gate") and the overall abstention; the report says that near-misses are decided
end to end in M6 and carries the exact phrase `original gate, not met` when the overall
abstention of the test "all" row is below 0.90.

Suite shape (read from evals/base.py): the `Suite` protocol is `run(model: BaseChatModel)`
and `evals.run.run_suite` wraps a CassetteChatModel around it. The KB suites need a database
session, not a chat model, so they are NOT registered in `evals.run.SUITES` (that registry is
asserted equal to {classifier, bitext-dev, bitext-test}); they are classes in `evals.suites`
with `name`, `gated`, and `async run(model=None) -> SuiteReport` (the argument is ignored).
`python -m evals.kb.report` runs them; `make eval` calls it after `evals.run`.
"""

from __future__ import annotations

import importlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from fakes.embedder import KB_DIR, REPO_ROOT, rag_module
from fakes.kb_cache import (
    CACHE_DIR,
    corpus_chunks,
    corpus_documents,
    kb_module,
    load_questions,
    result,
)


def good_results(n: int = 10, *, abstain_ok: bool = True) -> list[Any]:
    """Everything is right: the 4 unanswerable questions are out-of-domain and abstain."""
    rs: list[Any] = [result(f"a{i}", returned=("g",)) for i in range(n)]
    rs += [
        result(f"u{i}", answerable=False, returned=() if abstain_ok else ("x",)) for i in range(4)
    ]
    rs += [result("de1", returned=("g",), lang="de"), result("fr1", returned=("g",), lang="fr")]
    rs += [result("ty1", returned=("g",), typo=True)]
    return rs


CORPUS = {
    "documents": 13,
    "superseded_documents": 1,
    "sections": 88,
    "tokens_estimated": 12345,
    "tokens_measured": 11111,
}
META = {
    "embedding_model": "BAAI/bge-m3",
    "embedding_revision": "abc123",
    "rerank_model": "BAAI/bge-reranker-v2-m3",
    "rerank_revision": "def456",
    "built_at": "2026-12-17T12:00:00Z",
}


TUNING = {"threshold_interval": [0.0123, 0.0456], "dev_top_scores_within_factor_1_25": 2}


def render(test: list[Any], dev: list[Any] | None = None) -> str:
    metrics = kb_module("metrics")
    params = rag_module("retrieval").RetrievalParams(threshold=0.0289, rrf_k=42)
    split = {"test": metrics.breakdown(test), "dev": metrics.breakdown(dev or good_results())}
    return str(kb_module("run").render_report(split, CORPUS, params, META, tuning=TUNING))


# --- corpus statistics ----------------------------------------------------------------------


def test_corpus_stats_counts_the_published_corpus() -> None:
    stats = kb_module("run").corpus_stats(KB_DIR)
    docs = corpus_documents()
    published = [d for d in docs if d.status == "published"]
    assert stats["documents"] == len(published)
    assert stats["superseded_documents"] == len([d for d in docs if d.status == "superseded"])
    chunks = corpus_chunks(published_only=True)
    assert stats["sections"] == len(chunks)
    assert stats["tokens_estimated"] == sum(c.token_estimate for c in chunks)
    assert isinstance(stats["tokens_measured"], int)
    assert stats["tokens_measured"] > 0


def test_tokens_measured_comes_from_the_committed_cache_meta() -> None:
    meta = json.loads((CACHE_DIR / "meta.json").read_text("utf-8"))
    flat = json.dumps(meta)
    assert "tokens_measured" in flat
    stats = kb_module("run").corpus_stats(KB_DIR)
    values = [meta.get("tokens_measured"), meta.get("counts", {}).get("tokens_measured")]
    assert stats["tokens_measured"] in values


# --- the rendered report --------------------------------------------------------------------


def first_section(md: str) -> str:
    lines = md.splitlines()
    assert lines[0].startswith("# "), lines[0]
    heads = [i for i, line in enumerate(lines) if line.startswith("## ")]
    assert heads, "no sections"
    end = heads[1] if len(heads) > 1 else len(lines)
    return "\n".join(lines[heads[0] : end])


def test_the_first_section_after_the_title_is_the_corpus_size() -> None:
    sec = first_section(render(good_results()))
    assert re.match(r"## .*corpus", sec, re.IGNORECASE)
    for number in ("13", "88", "12345", "11111"):
        assert number in sec
    for word in ("documents", "sections", "tokens"):
        assert word in sec.lower()


def test_parameters_and_the_tuning_statement_follow() -> None:
    md = render(good_results())
    heads = [line for line in md.splitlines() if line.startswith("## ")]
    assert re.search(r"param", heads[1], re.IGNORECASE)
    assert "tuned on dev only" in md.lower()
    for text in ("0.0289", "42", "bge-m3", "bge-reranker-v2-m3"):
        assert text in md


def near_miss_answers_results() -> list[Any]:
    """The M4 situation: out-of-domain questions are refused, near-misses mostly answered. The
    overall abstention (4 of 8 = 0.5) is below the original gate, the out-of-domain one is 1.0."""
    rs: list[Any] = [result(f"a{i}", returned=("g",)) for i in range(10)]
    rs += [result(f"o{i}", answerable=False, returned=()) for i in range(4)]
    rs += [result(f"n{i}", answerable=False, near_miss=True, returned=("x",)) for i in range(4)]
    return rs


def test_report_has_all_metric_columns_and_group_rows() -> None:
    md = render(good_results())
    for col in ("recall@1", "recall@3", "recall@6", "MRR@6", "abstention", "false abstention"):
        assert col.lower() in md.lower(), col
    for group in ("all", "lang=en", "lang=de", "lang=fr", "typo", "clean"):
        assert re.search(rf"^\|\s*{re.escape(group)}\s*\|", md, re.MULTILINE), group


def sections(md: str) -> dict[str, str]:
    parts = re.split(r"^(?=## )", md, flags=re.MULTILINE)
    return {p.splitlines()[0]: p for p in parts if p.startswith("## ")}


def section_of(md: str, word: str) -> str:
    found = [body for head, body in sections(md).items() if re.search(word, head, re.IGNORECASE)]
    assert len(found) == 1, (word, list(sections(md)))
    return found[0]


def gated_out_results() -> list[Any]:
    """Distinct gated and ungated numbers: the gate abstains on two answerable questions whose
    gold section was ranked 1st and 3rd, and answers one unanswerable question."""
    rs: list[Any] = [result(f"a{i}", returned=("g",)) for i in range(4)]
    rs += [
        result("m1", returned=(), ranked=("g", "x")),
        result("m2", returned=(), ranked=("x", "y", "g")),
    ]
    rs += [result("m3", returned=("x",), ranked=("x", "y", "z", "w", "v", "u"))]
    rs += [result(f"u{i}", answerable=False, returned=()) for i in range(3)]
    rs += [result("u9", answerable=False, returned=("x",), ranked=("x",))]
    return rs


@pytest.mark.parametrize("word", ["test", "dev"])
def test_each_split_shows_the_ungated_ranking_and_the_gate_accuracy(word: str) -> None:
    rs = gated_out_results()
    md = render(rs, rs)
    body = section_of(md, rf"\b{word}\b")
    row_all = next(x for x in body.splitlines() if re.match(r"^\|\s*all\s*\|", x))
    head = next(x for x in body.splitlines() if "ungated" in x.lower() and x.startswith("|"))
    for key in ("ungated@1", "ungated@3", "ungated@6", "false abstention", "abstention"):
        assert key in head.lower(), key
    want = kb_module("metrics").breakdown(rs)["all"]
    assert want["ungated@1"] == pytest.approx(5 / 7)  # distinct from every gated number
    assert want["ungated@3"] == pytest.approx(6 / 7)
    assert want["ungated@6"] == pytest.approx(6 / 7)
    for key in ("ungated@1", "ungated@3", "ungated@6", "abstention", "false_abstention"):
        assert f"{want[key]:.3f}" in row_all, key
    # the order of the columns: ungated numbers are shown with the others in one row
    assert row_all.count("|") == head.count("|")


@pytest.mark.parametrize("word", ["test", "dev"])
def test_each_split_shows_the_abstention_by_kind_and_the_overall_one(word: str) -> None:
    rs = [
        *near_miss_answers_results(),
        result("n8", answerable=False, near_miss=True, returned=()),
        result("o9", answerable=False, returned=("x",)),
    ]
    md = render(rs, rs)
    body = section_of(md, rf"\b{word}\b")
    row_all = next(x for x in body.splitlines() if re.match(r"^\|\s*all\s*\|", x))
    head = next(x for x in body.splitlines() if "ungated" in x.lower() and x.startswith("|"))
    assert re.search(r"out[-_ ]of[-_ ]domain", head, re.IGNORECASE), head
    assert re.search(r"near[-_ ]miss", head, re.IGNORECASE), head
    want = kb_module("metrics").breakdown(rs)["all"]
    assert want["abstention_out_of_domain"] == pytest.approx(4 / 5)
    assert want["abstention_near_miss"] == pytest.approx(1 / 5)
    assert want["abstention"] == pytest.approx(5 / 10)
    for key in ("abstention_out_of_domain", "abstention_near_miss", "abstention"):
        assert f"{want[key]:.3f}" in row_all, key
    assert row_all.count("|") == head.count("|")


def test_the_near_miss_abstention_is_labelled_no_gate() -> None:
    md = render(near_miss_answers_results())
    lines = [x for x in md.splitlines() if re.search(r"near[-_ ]miss", x, re.IGNORECASE)]
    assert any("no gate" in x.lower() for x in lines), lines
    # and the near-miss abstention is never shown with a verdict
    assert not [x for x in lines if "FAIL" in x or "PASS" in x]


def test_the_gates_section_lists_the_three_m4_gates_and_defers_near_misses_to_m6() -> None:
    md = render(near_miss_answers_results())
    test_body = section_of(md, r"\btest\b(?![^\n]*\bdev\b)")
    gate_lines = [
        x for x in test_body.splitlines() if x.startswith("|") and ("PASS" in x or "FAIL" in x)
    ]
    assert len(gate_lines) == 3, gate_lines
    assert any("recall@6" in x and "0.90" in x for x in gate_lines)
    assert any("mrr@6" in x.lower() and "0.70" in x for x in gate_lines)
    assert any(
        re.search(r"out[-_ ]of[-_ ]domain", x, re.IGNORECASE) and "0.90" in x for x in gate_lines
    )
    assert not [x for x in gate_lines if "FAIL" in x]  # the overall abstention is not a gate
    assert re.search(r"near[-_ ]miss[^\n]*\bM6\b|\bM6\b[^\n]*near[-_ ]miss", md, re.IGNORECASE)


def test_a_low_overall_test_abstention_is_labelled_original_gate_not_met() -> None:
    md = render(near_miss_answers_results())
    assert "original gate, not met" in md
    assert "FAIL" not in md  # the gated numbers are fine: the label is not a verdict
    line = next(x for x in md.splitlines() if "original gate, not met" in x)
    assert "0.90" in line or "0.9" in line


def test_the_label_is_absent_when_the_original_gate_is_met_and_when_only_dev_is_low() -> None:
    assert "original gate, not met" not in render(good_results())
    assert "original gate, not met" not in render(good_results(), near_miss_answers_results())


def test_a_low_out_of_domain_abstention_fails_the_test_gate_even_with_a_high_overall_one() -> None:
    rs = [result(f"a{i}", returned=("g",)) for i in range(10)]
    rs += [result(f"o{i}", answerable=False, returned=("x",)) for i in range(2)]  # answered
    rs += [result(f"n{i}", answerable=False, near_miss=True, returned=()) for i in range(18)]
    md = render(rs)
    assert kb_module("metrics").breakdown(rs)["all"]["abstention"] == pytest.approx(0.9)
    assert "original gate, not met" not in md  # 0.90 is met
    line = next(x for x in md.splitlines() if "FAIL" in x)
    assert re.search(r"out[-_ ]of[-_ ]domain", line, re.IGNORECASE)


def test_the_report_states_the_threshold_interval_the_choice_and_the_crowding() -> None:
    md = render(good_results())
    body = section_of(md, r"param")
    for text in ("0.0123", "0.0456", "0.0289"):
        assert text in body, text
    assert "geometric mean" in body.lower()
    assert "0.0005" not in body
    line = next(x for x in body.splitlines() if "1.25" in x)
    assert re.search(r"\b2\b", line), line
    assert "interval" in body.lower()


def test_gates_pass_and_dev_is_labelled_not_gated() -> None:
    md = render(good_results())
    assert md.count("PASS") >= 3
    assert "FAIL" not in md
    assert re.search(r"reported,? not gated", md, re.IGNORECASE)
    assert md.lower().index("test") < md.lower().index("reported, not gated")


def test_gate_fail_is_shown_on_the_overall_test_row() -> None:
    md = render(good_results(abstain_ok=False))
    assert "FAIL" in md
    line = next(x for x in md.splitlines() if "abstention" in x.lower() and "FAIL" in x)
    assert "0.90" in line or "0.9" in line


def test_failed_ids_may_be_listed_but_never_question_text() -> None:
    bad = [result("a1", returned=("x",)), result("a2", returned=("g",))]
    bad += [result("u1", answerable=False, returned=())]
    md = render(bad)
    assert "a1" in md  # a failed id is listed where needed


@pytest.mark.parametrize("split", ["dev", "test"])
def test_no_question_text_of_either_split_appears_in_a_report(split: str) -> None:
    md = render(good_results())
    leaked = [q["id"] for q in load_questions(split) if q["question"] in md]
    assert not leaked
    # the committed report, when present, is held to the same rule
    for path in sorted((REPO_ROOT / "evals" / "reports").glob("*-kb.md")):
        text = path.read_text("utf-8")
        assert not [q["id"] for q in load_questions(split) if q["question"] in text], path.name


# --- suites ---------------------------------------------------------------------------------


def test_kb_suites_are_named_and_flagged() -> None:
    suites = importlib.import_module("evals.suites")
    dev, test = suites.KbDevSuite, suites.KbTestSuite
    assert (dev.name, test.name) == ("kb-dev", "kb-test")
    assert dev.gated is False
    assert test.gated is True


def test_kb_suites_are_not_in_the_chat_model_registry() -> None:
    run = importlib.import_module("evals.run")
    assert not {"kb-dev", "kb-test"} & set(run.SUITES)  # the M4 retrieval names; kb-e2e-* is M6.4
    assert not [name for name in run.SUITES if name.startswith("kb-") and "e2e" not in name]


def test_no_m4_ledger_line_is_needed() -> None:
    """Nothing in M4.4 calls a chat model: neither evals.kb modules nor the KB suites import
    the live model door or the ledger."""
    for name in ("cache", "metrics", "params", "tune", "run", "report"):
        mod = kb_module(name)
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "agent.llm.live" not in src, name
        assert "agent.llm.ledger" not in src, name
        assert "build_live_model" not in src, name
    assert importlib.import_module("evals.kb.scenarios")


# --- CLI and Makefile -----------------------------------------------------------------------


@pytest.mark.parametrize("module", ["evals.kb.build_cache", "evals.kb.report"])
def test_cli_help_exits_zero(module: str) -> None:
    p = subprocess.run(  # noqa: S603
        [sys.executable, "-m", module, "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert p.returncode == 0, p.stderr[-500:]
    assert "usage" in p.stdout.lower()


def make_n(target: str) -> str:
    p = subprocess.run(  # noqa: S603
        ["make", "-n", target],  # noqa: S607
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert p.returncode == 0, p.stderr
    return p.stdout


def test_make_kb_cache_runs_the_cache_builder() -> None:
    out = make_n("kb-cache")
    assert "evals.kb.build_cache" in out
    assert "--record" not in out
    assert "ANTHROPIC" not in out


def test_make_eval_also_runs_the_kb_report() -> None:
    out = make_n("eval")
    assert "evals.run" in out  # the M3 suites are still replayed
    assert "evals.kb.report" in out
    assert "-kb.md" in out


def test_make_kb_cache_is_the_only_target_calling_the_builder() -> None:
    text = (REPO_ROOT / "Makefile").read_text("utf-8")
    users = [line for line in text.splitlines() if "evals.kb.build_cache" in line and "\t" in line]
    assert len(users) == 1
