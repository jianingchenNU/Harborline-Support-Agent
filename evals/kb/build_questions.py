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
Steps 1-4 read batches 1 and 2 only, so the original membership of both splits is reproduced
exactly whatever is added later.

Owner ruling 2026-12-18 (steps 5 and 6 run only when their input files exist):
  5. Label audit (`source/audit_<date>.jsonl`, one line per audited question: split, verdict,
     gold_checked): "A question the KB no longer answers is relabelled unanswerable
     (near-miss). Apply the same rule to the test split blind". `relabelled` replaces the
     gold; `not_answerable` makes the question unanswerable, near-miss, without gold. The
     test split keeps its ids and order; nothing else in it changes.
  6. Dev enlargement (`source/checked_batch3.jsonl`): "at least 40 unanswerable in dev in
     total, half near-misses, plus enough answerable ones to keep the mix. If the 282 written
     questions include unused ones, use those first. The test split is not touched and not
     read." Candidates are the usable questions of batches 1-2 that are in neither split, then
     the usable questions of batch 3, without the ids of `source/excluded_<date>.json`
     (variants of existing questions). ALL answerable candidates are added. Unanswerable
     candidates are added as many as possible while the dev answerable share stays >= 0.75:
     unused batch 1-2 first, near-misses before the others, a seeded order inside each group.
     The script fails when dev ends with fewer than 40 unanswerable questions or fewer than
     half of them near-misses.

Owner ruling 2026-12-18, closing the evaluation design (step 7 runs only when its input file
exists):
  7. Out-of-domain additions (`source/checked_batch4.jsonl`): "Out-of-domain subset: 5 test
     questions cannot carry a 0.90 gate. Before the cache rebuild, the blind question subagent
     writes more out-of-domain questions (clearly outside a home-and-gift exporter's support
     scope; no KB knowledge needed), label-checked as before: test gets 25 more (30 in total),
     dev gets 16 more (25 in total). New ids are appended; existing ids and order stay."
     Every usable row of batch 4 must be `confirmed_unanswerable` and not a near-miss. A seeded
     sample stratified by (lang, typo) gives 25 questions to the END of the test split and 16
     to the END of the dev split (each group in id order, after the existing lines); the rest
     stay unused. Nothing already in either file changes. The out-of-domain additions are
     outside the answerable / near-miss mix: after this step the dev rule "answerable share
     >= 0.75" is checked on answerable / (answerable + near-miss).

Run: uv run --frozen python -m evals.kb.build_questions
It prints counts only, never question text; for the test split it prints the SHA-256 of the
sorted id list before and after and the number of changed lines, and for both splits the
SHA-256 of the lines that existed before step 7 (in the file on disk and as rebuilt).
"""

from __future__ import annotations

import argparse
import hashlib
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
ORIGINAL_BATCHES = ("checked_batch1.jsonl", "checked_batch2.jsonl")  # steps 1-4 read only these
ENLARGEMENT_BATCH = "checked_batch3.jsonl"
AUDIT_GLOB = "audit_*.jsonl"
EXCLUDED_GLOB = "excluded_*.json"
AUDIT_VERDICTS: tuple[str, ...] = ("confirmed", "relabelled", "not_answerable")
SEED_ADDITIONS = 20261218  # its own generator: the original selection is not disturbed
MIN_DEV_UNANSWERABLE = 40
MIN_DEV_ANSWERABLE_SHARE = (3, 4)  # 0.75 as a fraction: answerable * 4 >= total * 3
OUT_OF_DOMAIN_BATCH = "checked_batch4.jsonl"
OUT_OF_DOMAIN_ADDED = {"test": 25, "dev": 16}  # 30 and 25 out-of-domain questions in total
OUT_OF_DOMAIN_TOTAL = {"test": 30, "dev": 25}

Row = dict[str, Any]
Stratum = tuple[bool, str, bool]


def _read_jsonl(path: Path) -> list[Row]:
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]


def load_rows(source: Path = SOURCE) -> list[Row]:
    """The rows of batches 1 and 2: the input of the original selection and split."""
    rows: list[Row] = []
    for name in ORIGINAL_BATCHES:
        rows += _read_jsonl(source / name)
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


def build(source: Path = SOURCE) -> tuple[list[Row], list[Row]]:
    rng = random.Random(SEED)  # noqa: S311 - a reproducible sample, not a secret
    pool: dict[Stratum, list[Row]] = defaultdict(list)
    for raw in sorted(load_rows(source), key=lambda r: r["id"]):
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


def apply_audit(source: Path, test: list[Row], dev: list[Row]) -> dict[str, dict[str, int]] | None:
    """Step 5, in place. Counts per split and verdict; None when there is no audit file."""
    paths = sorted(source.glob(AUDIT_GLOB))
    if not paths:
        return None
    by_id = {r["id"]: (name, r) for name, rows in (("test", test), ("dev", dev)) for r in rows}
    counts = {name: dict.fromkeys(AUDIT_VERDICTS, 0) for name in ("dev", "test")}
    seen: set[str] = set()
    for path in paths:
        for entry in _read_jsonl(path):
            qid, verdict = entry["id"], entry["verdict"]
            if qid not in by_id or by_id[qid][0] != entry["split"]:
                raise ValueError(f"audit: {qid} is not a question of the {entry['split']} split")
            if verdict not in AUDIT_VERDICTS:
                raise ValueError(f"audit: {qid}: unknown verdict {verdict!r}")
            if qid in seen:
                raise ValueError(f"audit: {qid} is audited twice")
            seen.add(qid)
            name, row = by_id[qid]
            counts[name][verdict] += 1
            if verdict == "relabelled":
                if not row["answerable"] or not entry["gold_checked"]:
                    raise ValueError(f"audit: {qid}: relabelled needs an answerable question")
                row["gold"] = entry["gold_checked"]
            elif verdict == "not_answerable":
                row.update(answerable=False, near_miss=True, gold=[])
    return counts


def enlarge_dev(source: Path, test: list[Row], dev: list[Row]) -> dict[str, Any] | None:
    """Step 6, in place (dev only). Counts for split.json; None when there is no batch 3."""
    if not (source / ENLARGEMENT_BATCH).is_file():
        return None
    excluded: set[str] = set()
    for path in sorted(source.glob(EXCLUDED_GLOB)):
        excluded |= set(json.loads(path.read_text("utf-8"))["ids"])
    used = {r["id"] for r in (*test, *dev)}
    # (group, row): group 0 = unused questions of batches 1-2, group 1 = batch 3
    groups = ((0, load_rows(source)), (1, _read_jsonl(source / ENLARGEMENT_BATCH)))
    candidates: list[tuple[int, Row]] = []
    left_out_excluded = 0
    for group, raws in groups:
        for raw in sorted(raws, key=lambda r: r["id"]):
            if raw.get("issue") or raw["id"] in used:
                continue
            if raw["id"] in excluded:
                left_out_excluded += 1
                continue
            candidates.append((group, labelled(raw)))
    ids = [row["id"] for _, row in candidates]
    if len(ids) != len(set(ids)):
        raise ValueError("dev enlargement: an id appears in two batches")
    taken_texts = {r["question"] for r in (*test, *dev)}
    clash = sorted(row["id"] for _, row in candidates if row["question"] in taken_texts)
    if clash:
        raise ValueError(f"dev enlargement: the text of {clash} is already in a split")

    answerable = [(g, row) for g, row in candidates if row["answerable"]]
    unanswerable = [(g, row) for g, row in candidates if not row["answerable"]]
    rng = random.Random(SEED_ADDITIONS)  # noqa: S311 - a reproducible choice, not a secret
    rng.shuffle(unanswerable)  # then stable: batches 1-2 first, near-misses first
    unanswerable.sort(key=lambda item: (item[0], not item[1]["near_miss"]))
    n_answerable = sum(r["answerable"] for r in dev) + len(answerable)
    have = sum(not r["answerable"] for r in dev)
    num, den = MIN_DEV_ANSWERABLE_SHARE
    # answerable / (answerable + unanswerable) >= num / den
    most = n_answerable * (den - num) // num
    room = max(0, most - have)
    added_unanswerable = unanswerable[:room]
    added = [row for _, row in (*answerable, *added_unanswerable)]
    dev.extend(added)
    dev.sort(key=lambda r: r["id"])

    n_unanswerable = sum(not r["answerable"] for r in dev)
    n_near = sum(r["near_miss"] for r in dev)
    if n_unanswerable < MIN_DEV_UNANSWERABLE:
        raise ValueError(
            f"dev enlargement: dev has {n_unanswerable} unanswerable questions, fewer than"
            f" {MIN_DEV_UNANSWERABLE} (answerable {n_answerable}; the answerable share must stay"
            f" >= {num}/{den}, which allows {most}; {len(unanswerable)} candidates): more"
            " questions are needed"
        )
    if 2 * n_near < n_unanswerable:
        raise ValueError(
            f"dev enlargement: {n_near} of {n_unanswerable} unanswerable dev questions are"
            " near-misses, fewer than half"
        )

    def per_group(items: list[tuple[int, Row]]) -> dict[str, int]:
        return {
            "unused_batches_1_2": sum(1 for g, _ in items if g == 0),
            "batch_3": sum(1 for g, _ in items if g == 1),
        }

    return {
        "rule": "all usable answerable candidates; unanswerable candidates as many as the dev"
        f" answerable share >= {num}/{den} allows (unused batches 1-2 first, near-misses first,"
        " seeded order)",
        "seed": SEED_ADDITIONS,
        "usable_candidates": {
            "answerable": len(answerable),
            "unanswerable": len(unanswerable),
            "near_miss": sum(1 for _, row in unanswerable if row["near_miss"]),
        },
        "added": {
            "answerable": per_group(answerable),
            "unanswerable": per_group(added_unanswerable),
            "near_miss": sum(1 for _, row in added_unanswerable if row["near_miss"]),
        },
        "left_out": {
            "excluded_variants_of_existing_questions": left_out_excluded,
            "unanswerable_over_the_answerable_share_limit": len(unanswerable)
            - len(added_unanswerable),
        },
    }


def add_out_of_domain(source: Path, test: list[Row], dev: list[Row]) -> dict[str, Any] | None:
    """Step 7, in place: appends to the END of both splits. Counts for split.json; None when
    there is no batch 4."""
    if not (source / OUT_OF_DOMAIN_BATCH).is_file():
        return None
    raws = sorted(_read_jsonl(source / OUT_OF_DOMAIN_BATCH), key=lambda r: r["id"])
    usable = [labelled(raw) for raw in raws if not raw.get("issue")]
    wrong = sorted(r["id"] for r in usable if r["answerable"] or r["near_miss"])
    if wrong:
        raise ValueError(f"out-of-domain additions: {wrong} are not out-of-domain questions")
    used = {r["id"] for r in (*test, *dev)}
    ids = [r["id"] for r in usable]
    if len(ids) != len(set(ids)) or used & set(ids):
        raise ValueError("out-of-domain additions: an id is used twice")
    taken_texts = {r["question"] for r in (*test, *dev)}
    texts = [r["question"] for r in usable]
    clash = sorted(r["id"] for r in usable if r["question"] in taken_texts)
    if clash or len(texts) != len(set(texts)):
        raise ValueError(f"out-of-domain additions: a question text is used twice ({clash})")
    need = sum(OUT_OF_DOMAIN_ADDED.values())
    if len(usable) < need:
        raise ValueError(f"out-of-domain additions: need {need}, have {len(usable)}")

    rng = random.Random(SEED_ADDITIONS)  # noqa: S311 - a reproducible sample, not a secret
    strata: dict[tuple[str, bool], list[Row]] = defaultdict(list)
    for row in usable:
        strata[(row["lang"], row["typo"])].append(row)
    for key in sorted(strata):
        rng.shuffle(strata[key])
    added: dict[str, list[Row]] = {}
    for name in ("test", "dev"):  # test first; dev from what is left in each stratum
        sizes = {(False, *key): len(rows) for key, rows in strata.items()}
        take = allocate_test(sizes, OUT_OF_DOMAIN_ADDED[name])
        chosen: list[Row] = []
        for key in sorted(strata):
            n = take[(False, *key)]
            chosen += strata[key][:n]
            strata[key] = strata[key][n:]
        added[name] = sorted(chosen, key=lambda r: r["id"])
        if len(added[name]) != OUT_OF_DOMAIN_ADDED[name]:
            raise RuntimeError(f"out-of-domain additions: wrong number for {name}")
    test.extend(added["test"])
    dev.extend(added["dev"])

    for name, rows in (("test", test), ("dev", dev)):
        have = sum(1 for r in rows if not r["answerable"] and not r["near_miss"])
        if have != OUT_OF_DOMAIN_TOTAL[name]:
            raise ValueError(
                f"out-of-domain additions: {name} has {have} out-of-domain questions, not"
                f" {OUT_OF_DOMAIN_TOTAL[name]}"
            )
    n_answerable = sum(1 for r in dev if r["answerable"])
    n_near = sum(1 for r in dev if r["near_miss"])
    num, den = MIN_DEV_ANSWERABLE_SHARE
    if n_answerable * den < (n_answerable + n_near) * num:
        raise ValueError(
            f"dev: answerable {n_answerable} / (answerable + near-miss {n_near}) is below"
            f" {num}/{den}"
        )

    def strata_counts(rows: list[Row]) -> dict[str, int]:
        counts = Counter((r["lang"], r["typo"]) for r in rows)
        return {f"{lang}{'_typo' if typo else ''}": n for (lang, typo), n in sorted(counts.items())}

    return {
        "rule": "from the usable rows of batch 4 (all confirmed unanswerable, not near-miss) a"
        " seeded sample stratified by (lang, typo): 25 appended to the end of test, 16 appended"
        " to the end of dev, each in id order; the rest unused; the dev answerable share >="
        f" {num}/{den} is now answerable / (answerable + near-miss)",
        "seed": SEED_ADDITIONS,
        "batch_4": {"rows": len(raws), "usable": len(usable), "flagged": len(raws) - len(usable)},
        "usable_by_stratum": strata_counts(usable),
        "added": {name: len(rows) for name, rows in sorted(added.items())},
        "added_by_stratum": {name: strata_counts(rows) for name, rows in sorted(added.items())},
        "unused": len(usable) - need,
    }


def summary(rows: list[Row]) -> dict[str, Any]:
    return {
        "total": len(rows),
        "answerable": sum(r["answerable"] for r in rows),
        "unanswerable": sum(not r["answerable"] for r in rows),
        "near_miss": sum(r["near_miss"] for r in rows),
        "out_of_domain": sum(1 for r in rows if not r["answerable"] and not r["near_miss"]),
        "lang": dict(sorted(Counter(r["lang"] for r in rows).items())),
        "typo": sum(r["typo"] for r in rows),
    }


def _lines(rows: list[Row]) -> list[str]:
    return [json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows]


def _lines_sha256(lines: list[str]) -> str:
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def _ids_sha256(lines: list[str]) -> str:
    ids = sorted(json.loads(line)["id"] for line in lines)
    return hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m evals.kb.build_questions",
        description="Select and split the KB question set; apply the label audit and the dev"
        " enlargement and the out-of-domain additions when their input files exist. Prints"
        " counts and hashes only.",
    )
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    source: Path = args.source
    out: Path = args.out

    test, dev = build(source)
    original_test_ids = [r["id"] for r in test]
    info: dict[str, Any] = {"seed": SEED}
    audit = apply_audit(source, test, dev)
    enlargement = enlarge_dev(source, test, dev)
    if [r["id"] for r in test] != original_test_ids:
        raise RuntimeError("the test split changed its ids or their order")
    before_additions = {"test": _lines(test), "dev": _lines(dev)}
    out_of_domain = add_out_of_domain(source, test, dev)
    if [r["id"] for r in test][: len(original_test_ids)] != original_test_ids:
        raise RuntimeError("the test split changed its ids or their order")
    info |= {"test": summary(test), "dev": summary(dev)}
    if audit is not None:
        info["audit"] = audit
    if enlargement is not None:
        info["dev_enlargement"] = enlargement
    if out_of_domain is not None:
        info["out_of_domain_additions"] = out_of_domain

    new = {"test": _lines(test), "dev": _lines(dev)}
    for name in ("test", "dev"):
        kept = before_additions[name]
        if new[name][: len(kept)] != kept:
            raise RuntimeError(f"the {name} split changed a line that existed before step 7")
    test_path = out / "test.jsonl"
    if test_path.is_file():
        old_test = test_path.read_text("utf-8").splitlines(keepends=True)
        n = len(original_test_ids)
        before, after = _ids_sha256(old_test[:n]), _ids_sha256(new["test"][:n])
        same_order = [json.loads(x)["id"] for x in old_test[:n]] == original_test_ids
        changed = sum(1 for a, b in zip(old_test[:n], new["test"][:n], strict=False) if a != b)
        changed += abs(len(old_test[:n]) - n)
        print(f"test ids sha256 before (first {n}): {before}")
        print(f"test ids sha256 after  (first {n}): {after}")
        print(f"test ids and order unchanged: {before == after and same_order}")
        print(f"test lines changed among the first {n}: {changed}")
    for name in ("test", "dev"):
        path = out / f"{name}.jsonl"
        n = len(before_additions[name])
        if path.is_file():
            old = path.read_text("utf-8").splitlines(keepends=True)
            print(f"{name}: lines on disk before {len(old)}, after {len(new[name])}")
            print(f"{name} first {n} lines sha256 before: {_lines_sha256(old[:n])}")
        print(f"{name} first {n} lines sha256 after:  {_lines_sha256(new[name][:n])}")
        print(f"{name} file sha256 after: {_lines_sha256(new[name])}")
    out.mkdir(parents=True, exist_ok=True)
    for name in ("test", "dev"):
        (out / f"{name}.jsonl").write_text("".join(new[name]), "utf-8")
    (out / "split.json").write_text(json.dumps(info, indent=2, sort_keys=True) + "\n", "utf-8")
    print(json.dumps(info, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
