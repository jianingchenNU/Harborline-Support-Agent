"""Select and split the KB question set (M4.4). Deterministic: same inputs, same files.

Inputs: evals/kb/questions/source/checked_batch*.jsonl — questions written by a subagent that
saw only the outline and the section titles, then label-checked against the document text by a
second subagent (fields verdict, gold_checked, issue). This script
  1. drops every question the checker flagged (near-duplicate, product-specific fact);
  2. takes the checker's verdict as the label (answerable = ok | extended | relabelled |
     actually_answerable; unanswerable = confirmed_unanswerable | not_answerable, the latter
     counted as a near-miss);
  3. selects 192 answerable + 48 unanswerable by fixed per-stratum quotas (seeded sample);
  4. splits each stratum (answerable, lang, typo) into test and dev with the same seed:
     test 150 = 120 + 30, dev 90 = 72 + 18.
The split is made once, before any retrieval parameter is tuned (owner decision 2026-12-17).

Run: uv run --frozen python -m evals.kb.build_questions
"""

from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

SEED = 20261217
HERE = Path(__file__).resolve().parent
SOURCE = HERE / "questions" / "source"
OUT = HERE / "questions"

ANSWERABLE = {"ok", "extended", "relabelled", "actually_answerable"}
UNANSWERABLE = {"confirmed_unanswerable", "not_answerable"}
# (answerable, lang, typo) -> number selected. Sums: 192 answerable, 48 unanswerable.
QUOTA: dict[tuple[bool, str, bool], int] = {
    (True, "en", False): 129, (True, "en", True): 25,
    (True, "de", False): 16, (True, "de", True): 3,
    (True, "fr", False): 17, (True, "fr", True): 2,
    (False, "en", False): 31, (False, "en", True): 7,
    (False, "de", False): 5, (False, "fr", False): 4, (False, "fr", True): 1,
}  # fmt: skip
TEST_TOTAL = {True: 120, False: 30}

Row = dict[str, Any]
Stratum = tuple[bool, str, bool]


def load_rows() -> list[Row]:
    rows: list[Row] = []
    for path in sorted(SOURCE.glob("checked_batch*.jsonl")):
        rows += [json.loads(line) for line in path.read_text("utf-8").splitlines() if line]
    return rows


def labelled(row: Row) -> Row:
    verdict = row["verdict"]
    if verdict not in ANSWERABLE | UNANSWERABLE:
        raise ValueError(f"{row['id']}: unknown verdict {verdict!r}")
    answerable = verdict in ANSWERABLE
    return {
        "id": row["id"],
        "question": row["question"],
        "lang": row["lang"],
        "typo": bool(row["typo"]),
        "answerable": answerable,
        "near_miss": (not answerable)
        and (bool(row.get("near_miss")) or verdict == "not_answerable"),
        "gold": row["gold_checked"] if answerable else [],
    }


def allocate_test(sizes: dict[Stratum, int], total: int) -> dict[Stratum, int]:
    """Largest-remainder share of `total` over the strata, proportional to their sizes."""
    whole = sum(sizes.values())
    exact = {s: n * total / whole for s, n in sizes.items()}
    take = {s: int(x) for s, x in exact.items()}
    rest = sorted(sizes, key=lambda s: (-(exact[s] - take[s]), s))
    for s in rest[: total - sum(take.values())]:
        take[s] += 1
    return take


def build() -> tuple[list[Row], list[Row]]:
    rng = random.Random(SEED)  # noqa: S311 - a reproducible sample, not a secret
    pool: dict[Stratum, list[Row]] = defaultdict(list)
    for raw in sorted(load_rows(), key=lambda r: r["id"]):
        if raw.get("issue"):
            continue
        row = labelled(raw)
        pool[(row["answerable"], row["lang"], row["typo"])].append(row)
    selected: dict[Stratum, list[Row]] = {}
    for stratum, quota in sorted(QUOTA.items()):
        have = pool.get(stratum, [])
        if len(have) < quota:
            raise ValueError(f"stratum {stratum}: need {quota}, have {len(have)}")
        selected[stratum] = sorted(rng.sample(have, quota), key=lambda r: r["id"])
    test: list[Row] = []
    dev: list[Row] = []
    for answerable in (True, False):
        strata = {s: len(rows) for s, rows in selected.items() if s[0] is answerable}
        take = allocate_test(strata, TEST_TOTAL[answerable])
        for stratum in sorted(strata):
            rows = selected[stratum][:]
            rng.shuffle(rows)
            test += rows[: take[stratum]]
            dev += rows[take[stratum] :]
    return sorted(test, key=lambda r: r["id"]), sorted(dev, key=lambda r: r["id"])


def summary(rows: list[Row]) -> dict[str, Any]:
    return {
        "total": len(rows),
        "answerable": sum(r["answerable"] for r in rows),
        "unanswerable": sum(not r["answerable"] for r in rows),
        "near_miss": sum(r["near_miss"] for r in rows),
        "lang": dict(sorted(Counter(r["lang"] for r in rows).items())),
        "typo": sum(r["typo"] for r in rows),
    }


def main() -> None:
    test, dev = build()
    for name, rows in (("test", test), ("dev", dev)):
        text = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
        (OUT / f"{name}.jsonl").write_text(text, "utf-8")
    info = {"seed": SEED, "test": summary(test), "dev": summary(dev)}
    (OUT / "split.json").write_text(json.dumps(info, indent=2, sort_keys=True) + "\n", "utf-8")
    print(json.dumps(info, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
