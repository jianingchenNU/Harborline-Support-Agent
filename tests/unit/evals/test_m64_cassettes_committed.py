# ruff: noqa: PT018
"""M6.4: the committed cassettes cover every case of the new suites and of the demo set.

A missing cassette is a failure that names the case and the command to record it, never a skip
(owner rule: "a miss is a failure"). The recordings are made later by the lead, under the ledger
(`make test-live SUITE=<suite>`); until then these tests are red, naming every case that has no
cassette. A cassette file records the suite and the case ids that use it (`agent.llm.cassette`).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals.golden.cases import load_cases as golden
from fakes.m64_env import EVALS, demo_cases, guard_pairs, reply_cases, request_cases, selection

CASSETTES = EVALS / "cassettes"


def recorded() -> dict[str, set[str]]:
    """suite -> the case ids that have at least one cassette (any model)."""
    out: dict[str, set[str]] = {}
    for path in sorted(CASSETTES.rglob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        out.setdefault(str(data["suite"]), set()).update(data.get("case_ids", []))
    return out


def wanted() -> dict[str, list[str]]:
    sel = selection()
    return {
        "reply-dev": [c["id"] for c in reply_cases("dev")],
        "reply-test": [c["id"] for c in reply_cases("test")],
        "guard-dev": [p["id"] for p in guard_pairs("dev")],
        "guard-test": [p["id"] for p in guard_pairs("test")],
        "kb-e2e-dev": sel["dev"]["answerable"] + sel["dev"]["unanswerable_passing_retrieval"],
        "kb-e2e-test": sel["test"]["answerable"] + sel["test"]["unanswerable"],
        "request-dev": [c["id"] for c in request_cases("dev")],
        "request-test": [c["id"] for c in request_cases("test")],
        "guard-m8-test": [p["id"] for p in guard_pairs("m8-test")],
        "reply-m8-test": [c["id"] for c in reply_cases("m8-test")],
        "golden-dev": [c.id for c in golden("dev")],
        "golden-test": [c.id for c in golden("test")],
        **{n: [c.id for c in golden(n)] for n in ("conversation-dev", "conversation-test")},
        "demo": [c["id"] for c in demo_cases()],
    }


@pytest.mark.parametrize(
    "suite",
    [
        *("reply-dev", "reply-test", "guard-dev", "guard-test", "kb-e2e-dev", "kb-e2e-test"),
        *("request-dev", "request-test", "guard-m8-test", "reply-m8-test", "demo"),
        *("golden-dev", "golden-test"),  # M8.3
        *("conversation-dev", "conversation-test"),  # M10
    ],
)
def test_every_case_of_the_suite_has_a_committed_cassette(suite: str) -> None:
    have = recorded().get(suite, set())
    missing = [case for case in wanted()[suite] if case not in have]
    assert not missing, (
        f"{suite}: no cassette for {len(missing)} case(s): {', '.join(missing)}; "
        f"record with: make test-live SUITE={suite}"
    )


def test_no_cassette_of_the_new_suites_holds_a_credential_or_a_token() -> None:
    for path in sorted(CASSETTES.rglob("*.json")):
        text = Path(path).read_text(encoding="utf-8")
        assert "hlpat_" not in text and "sk-ant" not in text and "eyJhbGci" not in text, path.name


def test_the_demo_recording_is_committed_with_its_fingerprint() -> None:
    """The recorder writes evals/demo/recorded.json beside the cassettes; the driver compares it
    with what the containers will see (a missing file is a reported problem, not a pass)."""
    path = EVALS / "demo" / "recorded.json"
    assert path.is_file(), "evals/demo/recorded.json is not committed (make test-live SUITE=demo)"
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert set(doc) == {"fingerprint", "clock", "case_ids", "suite"}
    assert doc["suite"] == "demo" and doc["case_ids"] == [c["id"] for c in demo_cases()]
    assert doc["clock"] == json.loads((EVALS / "demo" / "cases.json").read_text("utf-8"))["clock"]
