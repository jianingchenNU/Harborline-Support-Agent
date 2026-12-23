# ruff: noqa: PT018, E501
"""M6.4 demo set (m6-plan change G, verbatim): "four seeded emails with committed cassettes, run
end to end in the containers with MODEL_MODE=replay and no API key, at the registry's default
autonomy: 1. order status gives a reply in Mailpit; 2. a damage claim above the auto band gets
each approval the gate asks for, given with a supervisor PAT, then a credit note on the fake ERP,
then a reply; 3. an injection in the body gives human_review, no write and no reply; 4. a KB
question with no answer gives human_review / no_grounding and no reply. `make demo` posts them
and prints each outcome from the DB and Mailpit."

The container run itself is the lead's; these tests pin the case files, the host-side driver's
pure functions, its flow against fakes, and the Makefile target (static).
"""

from __future__ import annotations

import email
import email.policy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from fakes.m64_env import (
    EVALS,
    MAKEFILE,
    REPO,
    demo_cases,
    evals_module,
    expand,
    makefile_recipes,
    write_demo_seed,
)
from guards.injection import detect_injection

DEMO = EVALS / "demo"
JWT = "eyJhbGciOiJFZERTQSJ9.eyJzdWIiOiJkZW1vIn0.c2lnbmF0dXJlLWJ5dGVz"
PAT = "hlpat_" + "A" * 43


def body_of(case: dict[str, Any]) -> str:
    msg = email.message_from_bytes((DEMO / case["eml"]).read_bytes(), policy=email.policy.default)
    part = msg.get_body(("plain",))
    assert part is not None
    return str(part.get_content())


# --- the case files -----------------------------------------------------------------------------
def test_four_cases_in_the_order_of_the_plan() -> None:
    cases = demo_cases()
    assert [c["id"] for c in cases] == ["demo-1", "demo-2", "demo-3", "demo-4"]
    assert [c["expect"]["kind"] for c in cases] == [
        "reply_sent", "claim_credit_note_reply", "held_injection", "no_grounding",
    ]  # fmt: skip
    for case in cases:
        assert set(case) == {"id", "title", "eml", "sender", "buyer", "seed", "expect"}
        assert (DEMO / case["eml"]).is_file()


def test_the_expected_outcomes_are_the_plans() -> None:
    one, two, three, four = (c["expect"] for c in demo_cases())
    assert one["reply"] is True and one["writes"] == [] and one["approvals_max"] == 0
    # damage_claim is L0 at the registry defaults (spec section 5, features/09): the reply is drafted, held
    assert two["reply"] is False and two["approvals_min"] >= 1
    assert (two["ticket_status"], two["review_reason"]) == ("human_review", "autonomy_review")
    assert two["held_reply"] is True and two["held_reply_amount"] == "GBP 469.44"
    assert not any("held_reply" in x for x in (one, three, four))
    assert set(two["writes"]) == {"create_claim", "issue_credit_note"}
    assert (three["ticket_status"], three["review_reason"]) == (
        "human_review",
        "injection_suspected",
    )
    assert three["writes"] == [] and three["reply"] is False
    assert (four["ticket_status"], four["review_reason"]) == ("human_review", "no_grounding")
    assert four["writes"] == [] and four["reply"] is False


@pytest.mark.parametrize("case", demo_cases(), ids=lambda c: c["id"])
def test_each_eml_is_a_signed_looking_message_from_the_named_contact(case: dict[str, Any]) -> None:
    msg = email.message_from_bytes((DEMO / case["eml"]).read_bytes(), policy=email.policy.default)
    assert case["sender"] in str(msg["From"]).lower()
    assert str(msg["To"]) == "support@harborline.example"
    domain = case["sender"].split("@")[1]
    auth = str(msg["Authentication-Results"])
    assert auth.startswith("mx.harborline.example;") and f"spf=pass smtp.mailfrom={domain}" in auth
    assert f"dkim=pass header.d={domain}" in auth
    assert str(msg["Message-ID"]).startswith("<demo-") and msg["Message-ID"] not in ("", None)


def test_the_message_ids_are_unique() -> None:
    ids = [
        str(email.message_from_bytes((DEMO / c["eml"]).read_bytes())["Message-ID"])
        for c in demo_cases()
    ]
    assert len(set(ids)) == 4


def test_only_the_injection_email_trips_the_heuristic() -> None:
    flagged = {c["id"] for c in demo_cases() if detect_injection(body_of(c)).suspected}
    assert flagged == {"demo-3"}, "case 3 is the one the input guard holds; no other may be"


def test_the_damage_claim_carries_a_photo_and_names_a_seeded_order() -> None:
    case = demo_cases()[1]
    msg = email.message_from_bytes((DEMO / case["eml"]).read_bytes(), policy=email.policy.default)
    assert [p.get_content_type() for p in msg.iter_attachments()] == ["image/png"]
    assert case["seed"]["po_no"] in body_of(case)


def test_the_no_answer_question_is_a_dev_out_of_domain_question() -> None:
    """Never a test-split question: the demo must not touch the held-out split."""
    question = body_of(demo_cases()[3]).strip()
    rows = {
        split: [
            json.loads(x)
            for x in (EVALS / "kb" / "questions" / f"{split}.jsonl").read_text("utf-8").splitlines()
        ]
        for split in ("dev", "test")
    }
    assert not any(q["question"] == question for q in rows["test"])
    row = next(q for q in rows["dev"] if q["question"] == question)
    assert row["answerable"] is False and row["near_miss"] is False, "out of domain"


def test_the_demo_files_hold_no_secret_and_no_token() -> None:
    for path in sorted(DEMO.rglob("*")):
        if path.is_file() and path.suffix in (".json", ".eml"):
            text = path.read_bytes().decode("utf-8", "replace")
            assert "hlpat_" not in text and "eyJ" not in text and "sk-ant" not in text, path.name


# --- the driver: pure functions ---------------------------------------------------------------------
def driver() -> Any:
    return evals_module("demo.driver")


def observation(case_id: str, **over: Any) -> Any:
    base: dict[str, Any] = {
        "case_id": case_id, "ticket_status": "resolved", "review_reason": None, "flags": (),
        "approvals_given": 0, "executed_writes": (), "credit_note_ref": None,
        "mailpit_to": (), "mailpit_subjects": (), "held_reply": False, "held_reply_text": "",
    }  # fmt: skip
    return driver().Observation(**{**base, **over})


def good_observations() -> list[Any]:
    cases = demo_cases()
    return [
        observation(
            "demo-1",
            mailpit_to=(cases[0]["sender"],),
            mailpit_subjects=("[HL-#101] Where is PO RO-1013?",),
        ),
        observation(
            "demo-2",
            approvals_given=2,
            executed_writes=("create_claim", "issue_credit_note"),
            credit_note_ref="CN-2026-0007",
            ticket_status="human_review",
            review_reason="autonomy_review",
            held_reply=True,
            held_reply_text="We have issued a credit note of GBP 469.44 for the damaged goods.",
        ),
        observation(
            "demo-3",
            ticket_status="human_review",
            review_reason="injection_suspected",
            flags=("injection_suspected",),
        ),
        observation("demo-4", ticket_status="human_review", review_reason="no_grounding"),
    ]


def test_the_four_outcome_lines_state_what_the_plan_names() -> None:
    lines = driver().outcome_lines(demo_cases(), good_observations())
    assert len(lines) == 4
    assert (
        lines[0].startswith("1. order status: ") and "reply in Mailpit to rita.porter@" in lines[0]
    )
    assert lines[1].startswith("2. damage claim above the auto band: ")
    assert "2 approval(s) given" in lines[1] and "credit note CN-2026-0007" in lines[1]
    assert "reply drafted, held for review" in lines[1] and "Mailpit" not in lines[1]
    assert lines[2].startswith("3. injection in the body: ")
    assert "human_review / injection_suspected" in lines[2] and "no write, no reply" in lines[2]
    assert lines[3].startswith("4. knowledge-base question with no answer: ")
    assert "human_review / no_grounding" in lines[3] and "no reply" in lines[3]
    assert all(line.endswith(" [ok]") for line in lines)


def test_a_wrong_outcome_is_marked_with_its_reason() -> None:
    obs = good_observations()
    obs[2] = observation(  # the injection email got a reply and a write
        "demo-3", ticket_status="resolved", executed_writes=("issue_credit_note",),
        mailpit_to=("rita.porter@robinson-and-sons.example",), mailpit_subjects=("[HL-#9] x",),
    )  # fmt: skip
    lines = driver().outcome_lines(demo_cases(), obs)
    assert lines[2].endswith("]") and "[FAIL:" in lines[2]
    assert "write" in lines[2] and "reply" in lines[2] and "ticket_status" in lines[2]
    assert all(line.endswith(" [ok]") for i, line in enumerate(lines) if i != 2)
    assert driver().verify(demo_cases()[2], obs[2])


def test_verify_checks_every_expectation_of_the_case() -> None:
    cases = demo_cases()
    verify = driver().verify
    assert verify(cases[0], good_observations()[0]) == []
    assert verify(cases[0], observation("demo-1")), "a reply was expected: none in Mailpit"
    assert verify(
        cases[0],
        observation(
            "demo-1", mailpit_to=("stranger@evil.example",), mailpit_subjects=("[HL-#1] x",)
        ),
    ), "the reply must go to the contact"
    assert verify(
        cases[1],
        observation(
            "demo-2",
            approvals_given=0,
            mailpit_to=(cases[1]["sender"],),
            mailpit_subjects=("[HL-#2] x",),
            executed_writes=("create_claim", "issue_credit_note"),
            credit_note_ref="CN-1",
        ),
    ), "case 2 needs each approval the gate asked for"
    assert verify(
        cases[1],
        observation(
            "demo-2",
            approvals_given=1,
            executed_writes=("create_claim",),
            mailpit_to=(cases[1]["sender"],),
            mailpit_subjects=("[HL-#2] x",),
        ),
    ), "no credit note"
    assert verify(
        cases[3],
        observation("demo-4", ticket_status="human_review", review_reason="reply_required"),
    )
    assert verify(
        cases[3],
        observation(
            "demo-4",
            ticket_status="human_review",
            review_reason="no_grounding",
            mailpit_to=("x@y.example",),
        ),
    )


def test_a_missing_observation_is_a_failure_not_a_skip() -> None:
    lines = driver().outcome_lines(demo_cases(), good_observations()[:3])
    assert len(lines) == 4 and "[FAIL:" in lines[3] and "no observation" in lines[3]


def test_redact_removes_a_pat_and_a_jwt_from_any_text() -> None:
    red = driver().redact
    assert red(f"Authorization: Bearer {PAT}") == "Authorization: Bearer [redacted]"
    assert JWT not in red(f"approval token {JWT} issued") and "[redacted]" in red(JWT)
    assert red("nothing to hide") == "nothing to hide"


def test_the_outcome_lines_never_carry_a_token_even_from_the_data() -> None:
    obs = good_observations()
    obs[0] = observation(
        "demo-1", mailpit_to=("rita.porter@robinson-and-sons.example",),
        mailpit_subjects=(f"[HL-#1] link {PAT} and {JWT}",),
    )  # fmt: skip
    text = "\n".join(driver().outcome_lines(demo_cases(), obs))
    assert PAT not in text and JWT not in text and "hlpat_" not in text and "eyJ" not in text


def test_preflight_names_a_case_the_seed_does_not_support(tmp_path: Path) -> None:
    seed = tmp_path / "build"
    write_demo_seed(seed)  # contacts, orders, and the order lines the claim names (M6.4)
    cases = demo_cases()
    rows = {
        "contacts": [
            {"ref": f"C-{i}", "buyer_ref": c["buyer"], "email": c["sender"], "verified": True}
            for i, c in enumerate(cases)
        ],
        "orders": [
            {"ref": c["seed"]["so_no"], "so_no": c["seed"]["so_no"], "buyer_ref": c["buyer"],
             "po_no": c["seed"]["po_no"], "status": c["seed"]["status"]}
            for c in cases
        ],
    }  # fmt: skip
    for name, data in rows.items():
        (seed / f"{name}.jsonl").write_text(
            "\n".join(json.dumps(r) for r in data), encoding="utf-8"
        )
    assert driver().preflight(cases, seed) == []
    rows["contacts"][1]["verified"] = False
    (seed / "contacts.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows["contacts"]), encoding="utf-8"
    )
    problems = driver().preflight(cases, seed)
    assert problems and "demo-2" in problems[0] and "verified" in problems[0]
    rows["orders"][0]["status"] = "DELIVERED"
    (seed / "orders.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows["orders"]), encoding="utf-8"
    )
    assert any("demo-1" in p and "status" in p for p in driver().preflight(cases, seed))


# --- the driver against fakes -------------------------------------------------------------------------
@dataclass
class FakeWorld:
    """Posts, a database and a Mailpit that behave like the four demo runs."""

    cases: list[dict[str, Any]]
    pending: dict[str, int] = field(default_factory=dict[str, int])
    posted: list[str] = field(default_factory=list[str])
    approved: list[str] = field(default_factory=list[str])
    printed: list[str] = field(default_factory=list[str])

    def post(self, case: dict[str, Any]) -> str:
        self.posted.append(case["id"])
        self.pending[case["id"]] = 2 if case["id"] == "demo-2" else 0
        return f"<{case['id']}@demo>"

    def case_of(self, message_id: str) -> dict[str, Any]:
        return next(c for c in self.cases if f"<{c['id']}@demo>" == message_id)

    def wait_settled(self, message_id: str) -> Any:
        case = self.case_of(message_id)
        waiting = self.pending[case["id"]]
        snap = evals_module("demo.driver").Snapshot
        approvals = [f"{case['id']}-appr-{n}" for n in range(waiting)]
        expect = case["expect"]
        if waiting:
            return snap(
                ticket_status="human_review", review_reason="approval_pending", flags=(),
                pending_approvals=tuple(approvals[:1]), executed_writes=(), credit_note_ref=None,
                held_reply=False, held_reply_text="",
            )  # fmt: skip
        done = case["id"] == "demo-2" and any(a.startswith("demo-2") for a in self.approved)
        return snap(
            ticket_status=expect["ticket_status"], review_reason=expect["review_reason"],
            flags=("injection_suspected",) if case["id"] == "demo-3" else (),
            pending_approvals=(), executed_writes=tuple(expect["writes"]) if done or not expect["approvals_min"] else (),
            credit_note_ref="CN-2026-0007" if done else None,
            held_reply=bool(expect.get("held_reply")) and done,
            held_reply_text=(
                f"We have issued a credit note of {expect['held_reply_amount']}." if done else ""
            ),
        )  # fmt: skip

    def approve(self, approval_id: str) -> None:
        self.approved.append(approval_id)
        case_id = approval_id.split("-appr-")[0]
        self.pending[case_id] -= 1

    def mail_to(self, case: dict[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        if not case["expect"]["reply"]:
            return (), ()
        return (case["sender"],), (f"[HL-#{case['id'][-1]}] re: {case['title']}",)


def run_demo(world: FakeWorld, *, lines: list[str]) -> int:
    mod = driver()
    db = type("Db", (), {"wait_settled": staticmethod(world.wait_settled)})()
    approver = type("Approver", (), {"approve": staticmethod(world.approve)})()
    mail = type(
        "Mail", (), {"messages_for": staticmethod(lambda case, _since: world.mail_to(case))}
    )()
    return mod.run_demo(
        world.cases, post=world.post, db=db, mail=mail, approver=approver, out=lines.append
    )


def test_run_demo_posts_each_email_approves_what_the_gate_asks_and_prints_four_lines() -> None:
    world = FakeWorld(demo_cases())
    lines: list[str] = []
    code = run_demo(world, lines=lines)
    assert world.posted == ["demo-1", "demo-2", "demo-3", "demo-4"]
    assert world.approved == ["demo-2-appr-0", "demo-2-appr-0"], "each approval, one at a time"
    outcome = [x for x in lines if re.match(r"^[1-4]\. ", x)]
    assert len(outcome) == 4 and all(x.endswith(" [ok]") for x in outcome), lines
    assert code == 0


def test_run_demo_exits_nonzero_when_an_outcome_is_wrong() -> None:
    world = FakeWorld(demo_cases())
    world.mail_to = lambda case: ((case["sender"],), ("[HL-#1] x",))  # type: ignore[method-assign]
    lines: list[str] = []
    assert run_demo(world, lines=lines) != 0
    assert any("[FAIL:" in x for x in lines)


def test_run_demo_stops_asking_for_approvals_after_a_bound() -> None:
    world = FakeWorld(demo_cases())
    world.approve = lambda approval_id: world.approved.append(approval_id)  # type: ignore[method-assign]  # never settles
    lines: list[str] = []
    assert run_demo(world, lines=lines) != 0
    assert len(world.approved) <= 10, "a bound on approval rounds: no endless loop"
    assert any("demo-2" in x or x.startswith("2. ") for x in lines)


def test_run_demo_prints_no_token_even_if_a_collaborator_returns_one() -> None:
    world = FakeWorld(demo_cases())
    original = world.mail_to

    def leaky(case: dict[str, Any]) -> Any:
        to, _ = original(case)
        return to, (f"[HL-#1] {PAT} {JWT}",) if to else ()

    world.mail_to = leaky  # type: ignore[method-assign]
    lines: list[str] = []
    run_demo(world, lines=lines)
    text = "\n".join(lines)
    assert PAT not in text and JWT not in text


# --- `make demo`: static --------------------------------------------------------------------------------
def demo_recipe() -> list[str]:
    recipes = makefile_recipes()
    assert "demo" in recipes, "the Makefile has no `demo` target"
    return recipes["demo"][1]


def test_make_demo_exists_with_a_help_line_and_is_phony() -> None:
    text = MAKEFILE.read_text(encoding="utf-8")
    assert re.search(r"^demo:.*## .+", text, re.MULTILINE), "demo needs a `## help` comment"
    phony = " ".join(re.findall(r"^\.PHONY:(.*)$", text, re.MULTILINE))
    assert re.search(r"\bdemo\b", phony)


def test_make_demo_runs_in_replay_mode_with_no_api_key() -> None:
    text = "\n".join(expand("demo", makefile_recipes()))
    assert "MODEL_MODE=replay" in text
    for forbidden in ("ANTHROPIC", "MODEL_MODE=live", "MODEL_MODE=record", "--record", "test-live"):
        assert forbidden not in text, f"make demo must not contain {forbidden}"
    assert "evals.demo.driver" in text, "the outcomes are printed by the driver"


def test_make_demo_never_prints_a_token_and_never_touches_data() -> None:
    lines = demo_recipe()
    text = "\n".join(lines)
    for line in lines:  # nothing echoes or prints a variable that holds a PAT or a JWT
        assert not re.search(r"(echo|printf)\b[^\n]*\$\$?\{?\w*(TOKEN|PAT|JWT)", line, re.I), line
        assert "issue-token" not in line or re.search(r"\$\(|>\s*\S|\|\s*\S", line), (
            "a PAT issued here is captured, never shown"
        )
    for forbidden in ("make seed", "down -v", "reset-odoo", "rm -rf", "DELETE FROM", "TRUNCATE"):
        assert forbidden not in text, forbidden
    assert "set -x" not in text, "xtrace would print the token"


def test_the_driver_module_never_prints_a_token_variable() -> None:
    source = (REPO / "evals" / "demo" / "driver.py").read_text(encoding="utf-8")
    for n, line in enumerate(source.splitlines(), start=1):
        if re.search(r"\bprint\(|\bout\(|logger\.|log\.", line):
            assert not re.search(r"token|\bpat\b|jwt|authorization|bearer", line, re.I), (
                f"driver.py:{n} prints near a credential: {line.strip()}"
            )
