"""Build the two fixed Bitext robustness samples (M3.9; data.md §4, eval.md §2.2).

    uv run python data/download.py bitext        # pinned CSV -> data/raw/bitext/ (git-ignored)
    uv run python -m evals.bitext.sample         # -> evals/bitext/dev.jsonl and test.jsonl

Owner ruling 2026-12-17: the sample drawn with `SEED` is the DEV sample (`dev.jsonl`, ids
`bx-`; prompts may be revised against it, it carries no threshold). The TEST sample
(`test.jsonl`, ids `bt-`) is drawn with `TEST_SEED` from the same CSV, the same 17 intents and
the same `INTENT_MAP`, after every row whose normalised utterance equals a dev utterance is
removed; the 0.85 threshold applies to it alone. The command prints counts only, never an
utterance, and refuses a CSV whose sha256 is not `RAW_SHA256`.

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
import hashlib
import json
import random
import re
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from agent.llm.cassette import scan_for_credentials

SEED = 20261216  # the dev sample (drawn 2026-12-16)
# The test sample (drawn 2026-12-17). Chosen once, as the date of the draw like `SEED`; never
# changed after looking at a result.
TEST_SEED = 20261217
DEV_PREFIX, TEST_PREFIX = "bx", "bt"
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
DEV_PATH = HERE / "dev.jsonl"
TEST_PATH = HERE / "test.jsonl"
RAW_PATH = (
    REPO
    / "data"
    / "raw"
    / "bitext"
    / "Bitext_Sample_Customer_Support_Training_Dataset_27K_responses-v11.csv"
)
# sha256 of that file at the pinned dataset revision (the same value as in data/sources.yaml).
RAW_SHA256 = "6f81102b0100b97b8468eb04368033a23206bf1fde9d53500d5806ec1001a434"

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
    id_prefix: str = DEV_PREFIX,
) -> list[dict[str, Any]]:
    """`per_intent` distinct utterances of every mapped intent (all when there are fewer).

    Pure and independent of the input order: per intent the distinct utterances are sorted and
    drawn with a generator seeded by `seed` and the intent name. Blank utterances and utterances
    that occur under more than one mapped intent (no single label) are left out. Output rows are
    `{id, utterance, bitext_intent, expected}`, ordered by intent then utterance, ids
    `<id_prefix>-0001`...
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
    return [{"id": f"{id_prefix}-{n:04d}", **row} for n, row in enumerate(out, start=1)]


def normalise(utterance: str) -> str:
    """The form in which two utterances count as the same: casefolded, whitespace collapsed,
    stripped."""
    return " ".join(utterance.casefold().split())


def disjoint_rows(
    rows: Iterable[Mapping[str, str]],
    taken: Iterable[str],
    *,
    intent_map: Mapping[str, str] | None = None,
) -> list[Mapping[str, str]]:
    """The mapped rows a second sample may be drawn from. Left out: every row whose normalised
    utterance equals one of `taken` (the utterances of the first sample), and every normalised
    utterance that occurs under more than one mapped intent. Of several spellings of one
    normalised utterance the smallest in sort order is kept, so that no sample drawn from the
    result holds the same utterance twice. Pure and independent of the input order."""
    mapping = INTENT_MAP if intent_map is None else intent_map
    excluded = {normalise(u) for u in taken}
    spellings: dict[str, set[str]] = {}
    intents: dict[str, set[str]] = {}
    for row in rows:
        intent = row.get(INTENT_COLUMN)
        utterance = row.get(UTTERANCE_COLUMN)
        if intent is None or intent not in mapping or not utterance or not utterance.strip():
            continue
        key = normalise(utterance)
        if key in excluded:
            continue
        spellings.setdefault(key, set()).add(utterance)
        intents.setdefault(key, set()).add(intent)
    return [
        {UTTERANCE_COLUMN: min(spellings[key]), INTENT_COLUMN: next(iter(intents[key]))}
        for key in sorted(spellings)
        if len(intents[key]) == 1
    ]


def draw_test_sample(
    rows: Iterable[Mapping[str, str]],
    dev: Iterable[Mapping[str, Any]],
    *,
    seed: int = TEST_SEED,
    per_intent: int = PER_INTENT,
    intent_map: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """The test sample: `stratified_sample` with `seed` over the rows that are disjoint from
    the dev sample `dev` (rows with an `utterance`), ids `bt-0001`..."""
    pool = disjoint_rows(rows, (str(r["utterance"]) for r in dev), intent_map=intent_map)
    return stratified_sample(
        pool, seed=seed, per_intent=per_intent, intent_map=intent_map, id_prefix=TEST_PREFIX
    )


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return [dict(row) for row in csv.DictReader(fh)]


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_jsonl(rows: Iterable[Mapping[str, Any]], path: Path) -> None:
    lines = [json.dumps(dict(r), ensure_ascii=False, sort_keys=False) for r in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _short(sample: list[dict[str, Any]]) -> list[str]:
    counts = Counter(r["bitext_intent"] for r in sample)
    return [intent for intent in sorted(INTENT_MAP) if counts.get(intent, 0) != PER_INTENT]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.bitext.sample")
    parser.add_argument("--source", type=Path, default=RAW_PATH, help="the downloaded CSV")
    parser.add_argument("--out-dir", type=Path, default=HERE, help="where dev.jsonl/test.jsonl go")
    args = parser.parse_args(argv)
    source: Path = args.source
    out_dir: Path = args.out_dir
    if not source.is_file():
        print(f"{source} not found; run: uv run python data/download.py bitext", file=sys.stderr)
        return 1
    actual = sha256_of(source)
    if actual != RAW_SHA256:
        print(f"{source.name}: sha256 {actual} is not the pinned {RAW_SHA256}", file=sys.stderr)
        return 1
    rows = read_csv(source)
    kept = eligible_rows(rows)
    dev = stratified_sample(kept, seed=SEED, id_prefix=DEV_PREFIX)
    test = draw_test_sample(kept, dev)
    overlap = {normalise(r["utterance"]) for r in dev} & {normalise(r["utterance"]) for r in test}
    for name, sample in (("dev", dev), ("test", test)):
        short = _short(sample)
        if short:
            print(f"{name}: not {PER_INTENT} utterances for {', '.join(short)}", file=sys.stderr)
            return 1
    if overlap:
        print(f"{len(overlap)} utterances are in both samples", file=sys.stderr)
        return 1
    write_jsonl(dev, out_dir / DEV_PATH.name)
    write_jsonl(test, out_dir / TEST_PATH.name)
    print(f"rows {len(rows)}, eligible {len(kept)}")
    print(f"dev: {len(dev)} utterances (seed {SEED}, ids {DEV_PREFIX}-) -> {DEV_PATH.name}")
    print(
        f"test: {len(test)} utterances (seed {TEST_SEED}, ids {TEST_PREFIX}-) -> {TEST_PATH.name}"
    )
    for intent in sorted(INTENT_MAP):
        print(f"  {intent} -> {INTENT_MAP[intent]}: {PER_INTENT} + {PER_INTENT}")
    return 0


__all__ = [
    "DEV_PATH",
    "INTENT_MAP",
    "MAX_UTTERANCE_CHARS",
    "PER_INTENT",
    "RAW_SHA256",
    "SEED",
    "TEST_PATH",
    "TEST_SEED",
    "disjoint_rows",
    "draw_test_sample",
    "eligible_rows",
    "is_eligible",
    "normalise",
    "stratified_sample",
]

if __name__ == "__main__":
    raise SystemExit(main())
