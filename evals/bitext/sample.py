"""Build the fixed Bitext robustness sample (M3.9; data.md §4, eval.md §2).

    uv run python data/download.py bitext        # pinned CSV -> data/raw/bitext/ (git-ignored)
    uv run python -m evals.bitext.sample         # -> evals/bitext/sample.jsonl

Source: "Bitext Customer Support LLM Chatbot Training Dataset" (CDLA-Sharing-1.0; notice and
attribution in `SAMPLE.md`). The raw file is untrusted data: it is read as CSV text, nothing in
it is executed or interpreted, and only the sampled utterances are committed.

`INTENT_MAP` holds the rows of data.md §4 that name ONE Harborline intent and enumerate their
Bitext intents (17). Not in the map: the rows with several targets (`delivery_options`,
`get_invoice`, `check_invoice`, `complaint`: they need manual relabelling) and the "account
intents" (not enumerated in data.md). Both are open with the owner; see `SAMPLE.md`.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from agent.llm.cassette import scan_for_credentials

SEED = 20261216
PER_INTENT = 10
MAX_UTTERANCE_CHARS = 500

INTENT_MAP: dict[str, str] = {
    "track_order": "order_status",
    "delivery_period": "order_status",
    "payment_issue": "invoice_payment_inquiry",
    "check_payment_methods": "invoice_payment_inquiry",
    "cancel_order": "order_cancellation",
    "check_cancellation_fee": "order_cancellation",
    "change_order": "order_modification",
    "change_shipping_address": "order_modification",
    "set_up_shipping_address": "order_modification",
    "get_refund": "refund_request",
    "track_refund": "refund_request",
    "check_refund_policy": "refund_request",
    "contact_human_agent": "other",
    "contact_customer_service": "other",
    "newsletter_subscription": "other",
    "registration_problems": "other",
    "review": "other",
}

UTTERANCE_COLUMN, INTENT_COLUMN = "instruction", "intent"

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
SAMPLE_PATH = HERE / "sample.jsonl"
RAW_PATH = (
    REPO
    / "data"
    / "raw"
    / "bitext"
    / "Bitext_Sample_Customer_Support_Training_Dataset_27K_responses-v11.csv"
)

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_URL = re.compile(r"https?://|www\.", re.IGNORECASE)


def is_eligible(utterance: str) -> bool:
    """An utterance that may be committed and sent: not blank, at most 500 characters, no e-mail
    address, no URL, no credential pattern. `{{Order Number}}`-style placeholders stay."""
    return (
        bool(utterance.strip())
        and len(utterance) <= MAX_UTTERANCE_CHARS
        and _EMAIL.search(utterance) is None
        and _URL.search(utterance) is None
        and not scan_for_credentials(utterance)
    )


def eligible_rows(rows: Iterable[Mapping[str, str]]) -> list[Mapping[str, str]]:
    return [r for r in rows if is_eligible(r.get(UTTERANCE_COLUMN) or "")]


def stratified_sample(
    rows: Iterable[Mapping[str, str]],
    *,
    seed: int = SEED,
    per_intent: int = PER_INTENT,
    intent_map: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """`per_intent` distinct utterances of every mapped intent (all when there are fewer).

    Pure and independent of the input order: per intent the distinct utterances are sorted and
    drawn with a generator seeded by `seed` and the intent name. Blank utterances and utterances
    that occur under more than one mapped intent (no single label) are left out. Output rows are
    `{id, utterance, bitext_intent, expected}`, ordered by intent then utterance, ids
    `bx-0001`...
    """
    mapping = INTENT_MAP if intent_map is None else intent_map
    by_intent: dict[str, set[str]] = {}
    for row in rows:
        intent = row.get(INTENT_COLUMN)
        utterance = row.get(UTTERANCE_COLUMN)
        if intent is not None and intent in mapping and utterance and utterance.strip():
            by_intent.setdefault(intent, set()).add(utterance)
    seen = Counter(u for utterances in by_intent.values() for u in utterances)
    out: list[dict[str, Any]] = []
    for intent in sorted(by_intent):
        pool = sorted(u for u in by_intent[intent] if seen[u] == 1)
        rng = random.Random(f"{seed}:{intent}")  # noqa: S311 - reproducible sampling, not security
        chosen = sorted(rng.sample(pool, min(per_intent, len(pool))))
        out += [
            {"utterance": u, "bitext_intent": intent, "expected": mapping[intent]} for u in chosen
        ]
    return [{"id": f"bx-{n:04d}", **row} for n, row in enumerate(out, start=1)]


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return [dict(row) for row in csv.DictReader(fh)]


def write_jsonl(rows: Iterable[Mapping[str, Any]], path: Path) -> None:
    lines = [json.dumps(dict(r), ensure_ascii=False, sort_keys=False) for r in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.bitext.sample")
    parser.add_argument("--source", type=Path, default=RAW_PATH, help="the downloaded CSV")
    parser.add_argument("--out", type=Path, default=SAMPLE_PATH)
    args = parser.parse_args(argv)
    source: Path = args.source
    out: Path = args.out
    if not source.is_file():
        print(f"{source} not found; run: uv run python data/download.py bitext", file=sys.stderr)
        return 1
    rows = read_csv(source)
    kept = eligible_rows(rows)
    sample = stratified_sample(kept)
    write_jsonl(sample, out)
    counts = Counter(r["bitext_intent"] for r in sample)
    print(f"rows {len(rows)}, eligible {len(kept)}, sampled {len(sample)} (seed {SEED})")
    for intent in sorted(INTENT_MAP):
        print(f"  {intent} -> {INTENT_MAP[intent]}: {counts.get(intent, 0)}")
    return 0


__all__ = [
    "INTENT_MAP",
    "MAX_UTTERANCE_CHARS",
    "PER_INTENT",
    "SEED",
    "eligible_rows",
    "is_eligible",
    "stratified_sample",
]

if __name__ == "__main__":
    raise SystemExit(main())
