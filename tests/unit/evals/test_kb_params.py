"""Frozen retrieval parameters (`evals/kb/params.json`) and the selection rule (M4.4).

Owner decisions: "Eval method: dev/test split, tune on dev only, numbers/thresholds on test."
and "If the test split is below a gate, the M3 rule applies: no retuning, committed as measured,
reported; any later change to retrieval then needs a new test sample."

Owner ruling 2026-12-18 (final; it corrects an inconsistency: "the gate asks for 0.90 of
out-of-domain questions refused; my threshold rule demanded all of them on dev"): "Threshold
rule, final: lower edge = the lowest threshold at which dev out-of-domain abstention is >= 0.90;
upper edge = the highest threshold with dev recall@6 >= 0.90 and dev MRR@6 >= 0.70 (the gate
levels; no extra margin); threshold = geometric mean of the two edges. Report both edges and the
dev scores within a factor of 1.25 of the chosen value."
The file records the interval, the number of dev top scores within a factor of 1.25 of the
choice (`dev_top_scores_within_factor_1_25`), the floors (`dev_floors`), the gate (`top_score`)
and the reranker input (`title_section_text`).
The selection functions are tested in test_kb_tune.py. The overall dev abstention is NOT
required here: near-miss questions are decided end to end in M6.
"""

from __future__ import annotations

import dataclasses
import json
import math
from typing import Any

import pytest

from fakes.embedder import rag_module
from fakes.kb_cache import METRIC_KEYS, PARAMS_PATH, UNGATED_KEYS, kb_module, load_questions

KEYS = {"dense_k", "fts_k", "rrf_k", "dense_weight", "fts_weight", "rerank_k", "threshold", "top_k"}


def raw() -> dict[str, Any]:
    return json.loads(PARAMS_PATH.read_text("utf-8"))


def test_params_file_records_where_it_was_tuned() -> None:
    p = raw()
    assert set(p) >= KEYS
    assert p["tuned_on"] == "dev"
    assert p["top_k"] == 6
    assert p["rerank_k"] == 20
    for key in ("tuned_at", "grid", "dev_metrics"):
        assert key in p, key
    assert isinstance(p["grid"], dict | list)


def test_params_record_the_gate_the_reranker_input_and_the_threshold_interval() -> None:
    p = raw()
    assert p["gate"] == "top_score"
    assert p["rerank_input"] == "title_section_text"
    lo, hi = p["threshold_interval"]
    assert lo < p["threshold"] < hi  # strictly inside: never on an edge, never on a dev score
    assert isinstance(p["selection_rule"], str)
    assert p["selection_rule"].strip()
    crowded = p["dev_top_scores_within_factor_1_25"]
    assert isinstance(crowded, int)
    assert not isinstance(crowded, bool)
    assert crowded >= 0


def test_the_threshold_is_the_geometric_mean_of_the_recorded_edges() -> None:
    p = raw()
    lo, hi = p["threshold_interval"]
    assert 0 < lo < hi
    assert p["threshold"] == pytest.approx(math.sqrt(lo * hi))
    assert p["threshold"] == pytest.approx(kb_module("tune").pick_threshold(lo, hi))


def test_the_dev_floors_are_recorded() -> None:
    assert raw()["dev_floors"] == kb_module("tune").DEV_FLOORS
    assert kb_module("tune").DEV_FLOORS == {"recall@6": 0.90, "mrr@6": 0.70}
    assert kb_module("tune").DEV_OUT_OF_DOMAIN_ABSTENTION == 0.90
    assert raw()["dev_out_of_domain_abstention"] == 0.90


def test_the_dev_metrics_meet_the_dev_floors_and_not_necessarily_the_overall_abstention() -> None:
    row = raw()["dev_metrics"]
    assert row["recall@6"] >= 0.90
    assert row["mrr@6"] >= 0.70
    assert row["abstention_out_of_domain"] >= 0.90  # no extra margin over the gate level
    # no requirement on row["abstention"] or row["abstention_near_miss"]: reported only
    assert row["n_out_of_domain"] == 25
    assert row["n_near_miss"] >= 1


def test_no_key_mentions_test() -> None:
    def keys(x: Any) -> list[str]:
        if isinstance(x, dict):
            return [str(k) for k in x] + [k for v in x.values() for k in keys(v)]
        if isinstance(x, list):
            return [k for v in x for k in keys(v)]
        return []

    assert not [k for k in keys(raw()) if "test" in k.lower()]


def test_dev_metrics_is_the_all_row_of_a_breakdown() -> None:
    row = raw()["dev_metrics"]
    for key in (*METRIC_KEYS[2:], *UNGATED_KEYS):
        if key.startswith("n_"):
            assert isinstance(row[key], int), key
        else:
            assert 0.0 <= row[key] <= 1.0, key
    for key in UNGATED_KEYS:
        assert key in row
    dev = load_questions("dev")
    assert row["n_answerable"] + row["n_unanswerable"] == len(dev)
    assert row["n_answerable"] == sum(1 for q in dev if q["answerable"])
    assert row["n_unanswerable"] >= 40
    assert row["n_out_of_domain"] + row["n_near_miss"] == row["n_unanswerable"]
    dev_ood = sum(1 for q in dev if not q["answerable"] and not q["near_miss"])
    assert row["n_out_of_domain"] == dev_ood
    assert row["ungated@1"] <= row["ungated@3"] <= row["ungated@6"]


def test_load_params_gives_valid_retrieval_params() -> None:
    p = kb_module("params").load_params()
    assert isinstance(p, rag_module("retrieval").RetrievalParams)
    data = raw()
    for key in KEYS:
        assert getattr(p, key) == data[key], key
    assert p.top_k == 6
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.top_k = 3  # pyright: ignore[reportAttributeAccessIssue]


def test_the_tuned_values_are_inside_the_searched_grid() -> None:
    p, grid = raw(), raw()["grid"]
    if isinstance(grid, dict):
        for key in ("rrf_k", "dense_weight", "fts_weight", "threshold"):
            if key in grid:
                assert p[key] in grid[key], key


# --- runtime defaults are the evaluated, frozen values -----------------------------------------


def test_every_runtime_default_equals_the_frozen_value() -> None:
    """A caller that passes no params (`kb_search`, `search`) must get the evaluated retrieval."""
    defaults = rag_module("retrieval").RetrievalParams()
    frozen = raw()
    for f in dataclasses.fields(defaults):
        assert f.name in frozen, f.name
        assert getattr(defaults, f.name) == frozen[f.name], f.name  # exact, threshold included


def test_load_params_equals_the_runtime_defaults() -> None:
    assert kb_module("params").load_params() == rag_module("retrieval").RetrievalParams()


def test_no_runtime_package_imports_evals() -> None:
    """The frozen values are literals in `rag.retrieval`; runtime code never imports `evals`."""
    import ast
    from pathlib import Path

    root = PARAMS_PATH.parents[2] / "packages"
    offenders: list[str] = []
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom) and node.level == 0
                else []
            )
            if any(n == "evals" or n.startswith("evals.") for n in names):
                offenders.append(str(Path(path).relative_to(root)))
    assert offenders == []
