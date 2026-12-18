"""The frozen retrieval parameters (`evals/kb/params.json`, written by `python -m
evals.kb.tune` from the dev split only; frozen once the test split has been run)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from rag.retrieval import RetrievalParams

PARAMS_PATH = Path(__file__).resolve().parent / "params.json"


def load_params(path: Path = PARAMS_PATH) -> RetrievalParams:
    data: dict[str, Any] = json.loads(path.read_text("utf-8"))
    if data.get("tuned_on") != "dev":
        raise ValueError(f"{path}: parameters must be tuned on dev (tuned_on is not 'dev')")
    return RetrievalParams(
        dense_k=int(data["dense_k"]),
        fts_k=int(data["fts_k"]),
        rrf_k=int(data["rrf_k"]),
        dense_weight=float(data["dense_weight"]),
        fts_weight=float(data["fts_weight"]),
        rerank_k=int(data["rerank_k"]),
        threshold=float(data["threshold"]),
        top_k=int(data["top_k"]),
    )


def load_tuning(path: Path = PARAMS_PATH) -> dict[str, Any]:
    """How the threshold was chosen, for the report: the two edges of the interval (lower: the
    lowest threshold at which dev out-of-domain abstention is at least 0.90; upper: the highest
    threshold that keeps the dev floors on recall@6 and MRR@6), the floors, and the number of
    dev top scores within a factor of 1.25 of the chosen value (the geometric mean of the two
    edges)."""
    data: dict[str, Any] = json.loads(path.read_text("utf-8"))
    lo, hi = data["threshold_interval"]
    floors: dict[str, Any] = data["dev_floors"]
    return {
        "threshold_interval": [float(lo), float(hi)],
        "dev_top_scores_within_factor_1_25": int(data["dev_top_scores_within_factor_1_25"]),
        "dev_floors": {str(k): float(v) for k, v in floors.items()},
        "dev_out_of_domain_abstention": float(data["dev_out_of_domain_abstention"]),
    }


__all__ = ["PARAMS_PATH", "load_params", "load_tuning"]
