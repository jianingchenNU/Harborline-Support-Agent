"""common.tickets.status: ticket status machine (rest-api.md "Ticket status machine")."""

from __future__ import annotations

import importlib
import itertools
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from common.errors import Conflict, ValidationError


def _m() -> Any:
    return importlib.import_module("common.tickets.status")


NAMES = [
    "new",
    "triaged",
    "in_progress",
    "awaiting_approval",
    "awaiting_customer",
    "resolved",
    "closed",
    "escalated",
    "human_review",
    "reopened",
]
HUMAN = ["human_review", "escalated"]

EDGES = [
    ("new", "triaged"),
    ("triaged", "in_progress"),
    ("in_progress", "awaiting_approval"),
    ("awaiting_approval", "in_progress"),
    ("in_progress", "awaiting_customer"),
    ("awaiting_customer", "resolved"),
    ("resolved", "closed"),
    ("in_progress", "resolved"),
    ("awaiting_customer", "in_progress"),
    ("resolved", "reopened"),
    ("reopened", "triaged"),
    ("reopened", "in_progress"),
    ("new", "closed"),
    # M7b.4: the person who has taken the ticket closes it
    *[(s, "closed") for s in ("triaged", "in_progress", "awaiting_customer", "reopened")],
    ("human_review", "escalated"),
    ("escalated", "human_review"),
    ("human_review", "triaged"),  # owner ruling 2026-12-17; reason-guarded by the service
    *[(h, t) for h in HUMAN for t in ("in_progress", "awaiting_customer", "resolved", "closed")],
    *[(s, h) for s in NAMES if s != "closed" for h in HUMAN if s != h],
]

ILLEGAL = [
    ("new", "resolved"),
    ("new", "in_progress"),
    ("triaged", "new"),
    ("triaged", "resolved"),
    ("resolved", "in_progress"),
    ("resolved", "triaged"),
    ("closed", "reopened"),
    ("awaiting_customer", "triaged"),
    ("escalated", "triaged"),  # only a review for a model reason has this exit
]


def _reason(target: str, source: str) -> str | None:
    return "because" if target in HUMAN or (source == "new" and target == "closed") else None


def test_members_and_values() -> None:
    assert {s.value for s in _m().TicketStatus} == set(NAMES)
    assert _m().TicketStatus.NEW == "new"


def test_happy_path_chain() -> None:
    m = _m()
    chain = ["new", "triaged", "in_progress", "awaiting_approval", "in_progress"]
    chain += ["awaiting_customer", "resolved", "closed"]
    for a, b in itertools.pairwise(chain):
        assert m.can_transition(m.TicketStatus(a), m.TicketStatus(b))
        m.validate_transition(m.TicketStatus(a), m.TicketStatus(b), None)


@pytest.mark.parametrize(("a", "b"), sorted(set(EDGES)))
def test_allowed_edges(a: str, b: str) -> None:
    m = _m()
    s, t = m.TicketStatus(a), m.TicketStatus(b)
    assert m.can_transition(s, t)
    m.validate_transition(s, t, _reason(b, a))
    assert t in m.ALLOWED[s]


@pytest.mark.parametrize(("a", "b"), ILLEGAL)
def test_illegal_edges(a: str, b: str) -> None:
    m = _m()
    assert not m.can_transition(m.TicketStatus(a), m.TicketStatus(b))
    with pytest.raises(Conflict):
        m.validate_transition(m.TicketStatus(a), m.TicketStatus(b), "because")


@pytest.mark.parametrize("b", NAMES)
def test_closed_is_terminal(b: str) -> None:
    m = _m()
    assert not m.can_transition(m.TicketStatus.CLOSED, m.TicketStatus(b))
    with pytest.raises(Conflict):
        m.validate_transition(m.TicketStatus.CLOSED, m.TicketStatus(b), "because")
    assert m.ALLOWED[m.TicketStatus.CLOSED] == frozenset()


@pytest.mark.parametrize("a", NAMES)
def test_same_status_is_conflict(a: str) -> None:
    m = _m()
    assert not m.can_transition(m.TicketStatus(a), m.TicketStatus(a))
    with pytest.raises(Conflict):
        m.validate_transition(m.TicketStatus(a), m.TicketStatus(a), "because")


@pytest.mark.parametrize("reason", [None, "", "   ", "\t\n"])
@pytest.mark.parametrize(
    ("a", "b"),
    [("in_progress", "human_review"), ("triaged", "escalated"), ("new", "closed")],
)
def test_reason_required(a: str, b: str, reason: str | None) -> None:
    m = _m()
    with pytest.raises(ValidationError):
        m.validate_transition(m.TicketStatus(a), m.TicketStatus(b), reason)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("new", "triaged"),
        ("resolved", "closed"),
        ("human_review", "closed"),
        ("in_progress", "resolved"),
    ],
)
def test_reason_not_required_elsewhere(a: str, b: str) -> None:
    m = _m()
    m.validate_transition(m.TicketStatus(a), m.TicketStatus(b), None)


status_st = st.sampled_from(NAMES)


@given(a=status_st, b=status_st)
def test_can_transition_agrees_with_validate(a: str, b: str) -> None:
    m = _m()
    s, t = m.TicketStatus(a), m.TicketStatus(b)
    if m.can_transition(s, t):
        m.validate_transition(s, t, "because")
    else:
        with pytest.raises(Conflict):
            m.validate_transition(s, t, "because")


@given(steps=st.lists(status_st, max_size=30))
def test_closed_absorbing_in_random_walks(steps: list[str]) -> None:
    m = _m()
    cur = m.TicketStatus.NEW
    for n in steps:
        nxt = m.TicketStatus(n)
        if m.can_transition(cur, nxt):
            cur = nxt
        if cur == m.TicketStatus.CLOSED:
            assert all(not m.can_transition(cur, m.TicketStatus(x)) for x in NAMES)


@given(a=st.sampled_from([n for n in NAMES if n != "closed"]))
def test_human_targets_reachable_in_one_step(a: str) -> None:
    m = _m()
    for h in HUMAN:
        if h != a:
            assert m.can_transition(m.TicketStatus(a), m.TicketStatus(h))


def test_every_status_reachable_from_new() -> None:
    m = _m()
    seen = {m.TicketStatus.NEW}
    todo = [m.TicketStatus.NEW]
    while todo:
        for n in m.ALLOWED[todo.pop()]:
            if n not in seen:
                seen.add(n)
                todo.append(n)
    assert {s.value for s in seen} == set(NAMES)
