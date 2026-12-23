"""M7 gate round 3, B2: every ticket flag the code writes is in a queue or is information only.

The flags are collected from the source: each `ticket.flags = [*ticket.flags, NAME]`, and the
constants of the two worker modules that write flags with SQL. A new flag without an entry in
the table below fails."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

from api.console.tickets import REVIEW_FLAGS

ROOT = Path(__file__).resolve().parents[3]
SQL_WRITERS = {"worker.sweeper": "STUCK_FLAG", "worker.sla": "UNCERTAIN_FLAG"}

REVIEW = "in REVIEW_FLAGS"
SPECIALIST = "the specialist queue"
WITH_STATUS = "set with `human_review` / `escalated` (or `review_requested`)"
INFORMATION = "information only"

TABLE: dict[str, tuple[str, str]] = {
    "unverified_reply": (REVIEW, ""),
    "cross_account_reference": (REVIEW, ""),
    "review_requested": (REVIEW, ""),
    "lookup_unavailable": (REVIEW, ""),
    "processing_stuck": (REVIEW, ""),
    "reply_uncertain": (REVIEW, ""),
    "escalation_signal": (REVIEW, ""),
    "human_requested": (SPECIALIST, ""),
    "sanctions_hit": (WITH_STATUS, "escalate: the ticket is `escalated`"),
    "bec_suspected": (WITH_STATUS, "escalate: the ticket is `escalated`"),
    "write_unconfirmed": (WITH_STATUS, "the run ends `execution_unconfirmed` with a person"),
    "unverified_sender": (WITH_STATUS, "set by `hand_to_human` as it hands over"),
    "injection_suspected": (WITH_STATUS, "the run goes to a person with this reason"),
    "attachment_quarantined": (INFORMATION, "the file was dropped; the text is answered"),
    "tool_not_allowed": (INFORMATION, "a refused tool call; the run has its own outcome"),
    "holding_reply_uncertain": (INFORMATION, "about the SLA holding reply, which answers nothing"),
    "lookalike_domain": (INFORMATION, "the sender is unverified, which has its own signal"),
}


def _sources() -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    for src in (*ROOT.glob("packages/*/src"), *ROOT.glob("apps/*/src")):
        for path in src.rglob("*.py"):
            found.append((".".join(path.relative_to(src).with_suffix("").parts), path))
    return found


def written_flags() -> set[str]:
    flags: set[str] = set()
    sql: set[str] = set()
    for module, path in _sources():
        text = path.read_text()
        if "flags = flags ||" in text:
            sql.add(module)
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.Assign):
                continue
            target, value = node.targets[0], node.value
            if not (isinstance(target, ast.Attribute) and target.attr == "flags"):
                continue
            assert isinstance(value, ast.List), f"{module}: flags written another way"
            for element in value.elts:
                if isinstance(element, ast.Starred):
                    continue
                if isinstance(element, ast.Constant):
                    flags.add(str(element.value))
                    continue
                assert isinstance(element, ast.Name), f"{module}: flags written another way"
                flags.add(getattr(importlib.import_module(module), element.id))
    assert sql == set(SQL_WRITERS), "another module writes flags with SQL"
    flags |= {getattr(importlib.import_module(m), name) for m, name in SQL_WRITERS.items()}
    return flags


def test_every_written_flag_has_an_entry() -> None:
    assert written_flags() == set(TABLE)


def test_the_review_flags_are_those_of_the_table() -> None:
    assert set(REVIEW_FLAGS) == {f for f, (place, _) in TABLE.items() if place == REVIEW}
