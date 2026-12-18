"""Helpers of the M4.4 tests: late-bound access to `evals.kb.*` (the tests are written before the
modules exist, so a missing implementation is a ModuleNotFoundError at the call, never a
collection error), repo paths, question loading and result builders.

The test split is held out: it is loaded programmatically for counts, fields and hashes only.
"""

from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path
from typing import Any

from fakes.embedder import KB_DIR, REPO_ROOT, rag_module

EVALS_KB = REPO_ROOT / "evals" / "kb"
CACHE_DIR = EVALS_KB / "cache"
QUESTIONS_DIR = EVALS_KB / "questions"
DEV_PATH = QUESTIONS_DIR / "dev.jsonl"
TEST_PATH = QUESTIONS_DIR / "test.jsonl"
PARAMS_PATH = EVALS_KB / "params.json"
RESULTS_TEST_PATH = EVALS_KB / "results" / "test.json"
REPORTS_DIR = REPO_ROOT / "evals" / "reports"
MAX_CACHE_BYTES = 4 * 1024 * 1024
GROUPS = (
    "all", "lang=en", "lang=de", "lang=fr", "typo", "clean", "near_miss", "out_of_scope",
)  # fmt: skip
METRIC_KEYS = (
    "n_answerable", "n_unanswerable", "recall@1", "recall@3", "recall@6", "mrr@6",
    "abstention", "false_abstention",
)  # fmt: skip


def kb_module(name: str) -> Any:
    """`kb_module("cache")` -> the module `evals.kb.cache`."""
    return importlib.import_module(f"evals.kb.{name}")


def load_questions(split: str) -> list[dict[str, Any]]:
    path = {"dev": DEV_PATH, "test": TEST_PATH}[split]
    return [json.loads(x) for x in path.read_text("utf-8").splitlines() if x.strip()]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def corpus_documents() -> list[Any]:
    return rag_module("documents").load_directory(KB_DIR)


def corpus_chunks(*, published_only: bool = False) -> list[Any]:
    chunking = rag_module("chunking")
    docs = corpus_documents()
    if published_only:
        docs = [d for d in docs if d.status == "published"]
    return [c for d in docs for c in chunking.chunk_document(d)]


def result(
    qid: str = "q",
    *,
    answerable: bool = True,
    returned: tuple[str, ...] = (),
    gold: frozenset[str] | None = None,
    lang: str = "en",
    typo: bool = False,
    near_miss: bool = False,
    status: str | None = None,
) -> Any:
    """A `QuestionResult`; an answerable question gets the gold chunk `g` unless told."""
    if gold is None:
        gold = frozenset({"g"}) if answerable else frozenset()
    return kb_module("metrics").QuestionResult(
        id=qid,
        lang=lang,
        typo=typo,
        answerable=answerable,
        near_miss=near_miss,
        status=status or ("ok" if returned else "no_match"),
        returned=returned,
        gold=gold,
    )
