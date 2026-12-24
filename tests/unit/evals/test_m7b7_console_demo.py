"""M7.B7: the parts of `make demo-ui` that need no stack: the file with the access tokens, the
overlay, waiting for a person, and the driver's run with them."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from evals.demo import console
from evals.demo.driver import MISS_TEXT, Snapshot, load_cases, run_demo


# --- the file with the access tokens -------------------------------------------------------------
def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_the_file_is_private_from_the_moment_it_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[int] = []
    fdopen = os.fdopen

    def spy(handle: int, *args: Any, **kw: Any) -> Any:
        seen.append(stat.S_IMODE(os.fstat(handle).st_mode))
        return fdopen(handle, *args, **kw)

    monkeypatch.setattr(os, "fdopen", spy)
    before = os.umask(0)
    try:
        console.write_private(tmp_path / "new" / "file.txt", "content")
    finally:
        os.umask(before)
    assert seen == [0o600], "before the first byte is written, with the widest umask"
    assert mode(tmp_path / "new" / "file.txt") == 0o600
    assert mode(tmp_path / "new") == 0o700


def test_an_older_file_is_replaced_whatever_its_rights(tmp_path: Path) -> None:
    path = tmp_path / "file.txt"
    path.write_text("old, and longer than the new one")
    path.chmod(0o644)
    console.write_private(path, "new")
    assert path.read_text() == "new"
    assert mode(path) == 0o600
    assert list(tmp_path.iterdir()) == [path], "nothing else is left"


def test_a_link_is_replaced_and_its_target_is_not_touched(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text("untouched")
    path = tmp_path / "file.txt"
    path.symlink_to(target)
    console.write_private(path, "new")
    assert not path.is_symlink()
    assert path.read_text() == "new"
    assert target.read_text() == "untouched"


def test_a_failed_write_leaves_the_old_file_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "file.txt"
    path.write_text("old")

    def refuse(*_: Any) -> None:
        raise OSError("no")

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(OSError, match="no"):
        console.write_private(path, "new")
    assert path.read_text() == "old"
    assert list(tmp_path.iterdir()) == [path]


# --- the overlay ---------------------------------------------------------------------------------
def test_the_overlay_changes_only_what_a_person_does_with_the_last_three_emails() -> None:
    cases = load_cases()
    changed = console.with_overlay(cases)
    assert changed[0] == cases[0]
    for n in (2, 3):  # untouched, they end as in `make demo`
        own = changed[n]["expect"]
        assert {k: v for k, v in own.items() if k != "after_person"} == cases[n]["expect"]
    before, after = cases[1]["expect"], changed[1]["expect"]
    assert {k: v for k, v in after.items() if before.get(k) != v} == {
        "ticket_status": "resolved",
        "review_reason": None,
        "reply": True,
        "held_reply": False,
        "wait_release": True,
    }
    assert cases == load_cases(), "the cases themselves are not changed"


@pytest.mark.parametrize("change", [{"demo-9": {"reply": True}}, {"demo-2": {"replly": True}}])
def test_an_overlay_with_a_misspelt_name_is_refused(tmp_path: Path, change: Any) -> None:
    path = tmp_path / "overlay.json"
    path.write_text(json.dumps({"expect": change}))
    with pytest.raises(ValueError, match="overlay"):
        console.with_overlay(load_cases(), path)


# --- waiting for a person ------------------------------------------------------------------------
class FakeReader:
    """Answers in turn; the last one stays."""

    def __init__(self, statuses: Sequence[str] = (), ends: Sequence[str | None] = ()) -> None:
        self.statuses = list(statuses)
        self.ends = list(ends)

    def approval(self, approval_id: str) -> tuple[str, int]:
        return (self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]), 100002

    def reply_end(self, message_id: str) -> str | None:
        return self.ends.pop(0) if len(self.ends) > 1 else self.ends[0]

    def handled(self, message_id: str) -> tuple[int, str | None]:
        return 100003, self.reply_end(message_id)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def waiter[W: console.Waiter](
    kind: type[W], reader: FakeReader, sleep: Any = None
) -> tuple[W, Clock, list[str]]:
    clock, lines = Clock(), list[str]()
    made = kind(
        cast(console.Reader, reader),
        lines.append,
        now=lambda: clock.now,
        sleep=sleep or clock.sleep,
    )
    return made, clock, lines


WAITING = "awaiting_approval"


@pytest.mark.parametrize(
    ("status", "approved"),
    [("approved", True), ("consumed", True), ("rejected", False), ("taken_over", False)],
)
def test_the_approver_waits_until_a_person_has_decided(status: str, approved: bool) -> None:
    approver, clock, lines = waiter(
        console.ConsoleApprover, FakeReader([WAITING, WAITING, WAITING, status])
    )
    assert approver.approve("a") is approved
    assert clock.now == 2 * console.POLL_S
    text = "\n".join(lines)
    assert "HL-#100002" in text
    assert "only Approve" in "\n".join(lines[:-1]), "said before the decision"
    assert status.replace("_", " ") in lines[-1]


def test_the_approver_gives_up_after_thirty_minutes() -> None:
    approver, clock, lines = waiter(console.ConsoleApprover, FakeReader([WAITING]))
    assert approver.approve("a") is False
    assert clock.now == 30 * 60
    assert "No decision" in lines[-1]


def test_the_wait_for_the_release_ends_with_the_event_or_after_the_limit() -> None:
    wait, clock, lines = waiter(console.ConsoleRelease, FakeReader(ends=[None, "reply.sent"]))
    wait("m")
    assert clock.now == console.POLL_S
    assert "reply.sent" in lines[-1]
    wait, clock, lines = waiter(console.ConsoleRelease, FakeReader(ends=[None]))
    wait("m")
    assert clock.now == 30 * 60
    assert "no decision" in lines[-1]


def test_the_wait_for_the_answers_by_hand_ends_with_all_of_them_or_after_the_limit() -> None:
    ends = [None, None, None, None, "ticket.closed", "reply.sent"]  # the first two: the numbers
    wait, clock, lines = waiter(console.ConsoleByHand, FakeReader(ends=ends))
    wait(["m3", "m4"])
    assert clock.now == console.POLL_S
    assert [x.split(": ")[1] for x in lines[-2:]] == [
        "you closed the ticket.",
        "your reply was sent.",
    ]
    said = "\n".join(lines)
    assert "Take ticket, Write a reply" in said
    assert "Mine" in said
    wait, clock, lines = waiter(console.ConsoleByHand, FakeReader(ends=[None]))
    wait(["m3"])
    assert clock.now == 30 * 60
    assert "stays in Review" in lines[-1]


# --- the run -------------------------------------------------------------------------------------
class World:
    """The four emails; demo-2 asks for one approval and then holds its reply. `ends`: what a person
    does with demo-3 and demo-4 (status, reason, whether a mail was sent)."""

    def __init__(self) -> None:
        self.approval = WAITING
        self.released = False
        self.ends: dict[str, tuple[str, str | None, bool]] = {}

    def post(self, case: Any) -> str:
        return str(case["id"])

    def wait_settled(self, message_id: str) -> Snapshot:
        expect = next(c for c in load_cases() if c["id"] == message_id)["expect"]
        flags = ("injection_suspected",) if message_id == "demo-3" else ()
        if message_id in self.ends:
            status, reason, _ = self.ends[message_id]
            return Snapshot(status, reason, flags, (), (), None)
        if message_id != "demo-2":
            return Snapshot(expect["ticket_status"], expect["review_reason"], flags, (), (), None)
        if self.approval == WAITING:
            return Snapshot(WAITING, None, (), ("a",), (), None)
        if self.approval != "approved":
            return Snapshot("human_review", "model_unavailable", (), (), (), None)
        writes = tuple(expect["writes"])
        if self.released:
            return Snapshot("resolved", None, (), (), writes, "CN-1")
        return Snapshot("human_review", "autonomy_review", (), (), writes, "CN-1", True, "text")

    def recent_reply_counts(self, _senders: Any) -> dict[str, int]:
        return {}

    def messages_for(self, case: Any, since: Any) -> tuple[list[str], list[str]]:
        sent = case["id"] == "demo-1" or (case["id"] == "demo-2" and self.released)
        sent = sent or self.ends.get(case["id"], ("", None, False))[2]
        return ([case["sender"]], ["[HL-#1] Re: x"]) if sent else ([], [])


class Person:
    def __init__(
        self, world: World, decision: str | None, lines: list[str],
        ends: dict[str, tuple[str, str | None, bool]],
    ) -> None:  # fmt: skip
        self.world, self.decision, self.asked = world, decision, 0
        self.lines, self.ends, self.lines_before = lines, ends, -1

    def approve(self, approval_id: str) -> bool:
        self.asked += 1
        self.world.approval = self.decision or WAITING
        return self.decision == "approved"

    def release(self, message_id: str) -> None:
        assert message_id == "demo-2"
        self.world.released = True

    def by_hand(self, message_ids: Sequence[str]) -> None:
        assert list(message_ids) == ["demo-3", "demo-4"]
        self.lines_before = len(self.lines)
        self.world.ends = self.ends


def run(
    decision: str | None, ends: dict[str, tuple[str, str | None, bool]] | None = None
) -> tuple[int, list[str], Person]:
    world, lines = World(), list[str]()
    person = Person(world, decision, lines, ends or {})
    code = run_demo(
        console.with_overlay(load_cases()),
        post=world.post,
        db=world,
        mail=world,
        approver=person,
        out=lines.append,
        release=person.release,
        by_hand=person.by_hand,
        miss_text=console.NOT_RECORDED,
    )
    return code, lines, person


def test_approved_and_released_every_outcome_is_ok() -> None:
    code, lines, person = run("approved")
    assert code == 0, lines
    assert [x[:2] for x in lines] == ["1.", "2.", "3.", "4."]
    assert "1 approval(s) given, credit note CN-1, reply in Mailpit to kayleigh" in lines[1]
    assert person.asked == 1
    assert person.lines_before == 2, "the first two results are there before the last wait"


def test_emails_answered_or_closed_by_a_person_are_ok_and_show_the_mail() -> None:
    answered = ("awaiting_customer", None, True)
    code, lines, _ = run("approved", {"demo-3": answered, "demo-4": ("closed", "spam", False)})
    assert code == 0, lines
    assert "awaiting_customer, no write, reply in Mailpit to kenneth" in lines[2]
    assert "closed / spam, no write, no reply" in lines[3]


def test_an_answered_ticket_without_its_mail_is_a_failure() -> None:
    code, lines, _ = run("approved", {"demo-3": ("awaiting_customer", None, False)})
    assert code == 1
    assert "[FAIL: no reply in Mailpit]" in lines[2]


def test_a_rejection_is_a_failed_outcome_that_does_not_ask_for_a_recording() -> None:
    code, lines, person = run("rejected")
    assert code == 1
    assert person.asked == 1
    assert "0 approval(s) given" in lines[1]
    assert console.NOT_RECORDED in lines[1]
    assert MISS_TEXT not in "\n".join(lines)
    assert "make test-live" not in "\n".join(lines)


def test_no_decision_ends_that_email_and_the_others_still_run() -> None:
    code, lines, person = run(None)
    assert code == 1
    assert person.asked == 1, "not asked again"
    assert len(lines) == 4
    assert [x.endswith("[ok]") for x in lines] == [True, False, True, True]


def test_ctrl_c_ends_the_wait_with_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_prepare(*_: Any, **__: Any) -> None: ...

    def interrupted(*_: Any, **__: Any) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(console, "prepare", no_prepare)
    monkeypatch.setattr(console, "run_demo", interrupted)
    lines: list[str] = []
    world: Any = World()
    file = tmp_path / "file.txt"
    code = console.run_with_console(
        load_cases(), post=world.post, db=world, mail=world, out=lines.append,
        clock=datetime(2026, 12, 8, tzinfo=UTC), address="http://localhost:3456", file=file,
        mailbox="http://localhost:4567",
        database_url="not used",
    )  # fmt: skip
    assert code == 130
    assert "still up at http://localhost:3456" in lines[-1]
    said = "\n".join(lines[:-1])
    assert "http://localhost:3456" in said
    assert str(file) in said
    assert "only Approve" in said
