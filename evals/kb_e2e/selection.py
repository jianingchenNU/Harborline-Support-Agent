"""The fixed selection of the KB end-to-end eval (evals/kb_e2e/selection.json), made before any
recording: the answerable questions are a seeded sample (`select_answerable`), the test
unanswerables are all 56, the dev unanswerables are those the frozen M4 retrieval does not
abstain on."""

from __future__ import annotations

import json
import random
from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

SELECTION_PATH = Path(__file__).resolve().parent / "selection.json"
SEED = 6040


def select_answerable(ids: Iterable[str], k: int) -> list[str]:
    """`sorted(random.Random(SEED).sample(sorted(ids), k))`: independent of the input order."""
    return sorted(random.Random(SEED).sample(sorted(ids), k))  # noqa: S311  (a fixed sample)


def load_selection(path: Path = SELECTION_PATH) -> dict[str, Any]:
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("seed") != SEED:
        raise ValueError(f"{path}: the selection file does not carry seed {SEED}")
    return cast(dict[str, Any], data)


def selected_ids(split: str, path: Path = SELECTION_PATH) -> tuple[list[str], list[str]]:
    """(answerable ids, unanswerable ids) of `split`, as the file lists them."""
    sel = load_selection(path)[split]
    unanswerable = sel["unanswerable"] if split == "test" else sel["unanswerable_passing_retrieval"]
    return list(sel["answerable"]), list(unanswerable)


__all__ = ["SEED", "SELECTION_PATH", "load_selection", "select_answerable", "selected_ids"]
