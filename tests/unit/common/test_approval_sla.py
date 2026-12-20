"""M5.6: the pure logic of the approval SLA (m5b-plan §7.2): which steps are due, which roles'
keys are still missing, which pools a reassignment goes to. Interface fixed by these tests:

    common.approvals.sla.due_steps(now, remind_at, due_at) -> list[str]   # "remind", "reassign"
    common.approvals.sla.missing_roles(required, given) -> list[str]      # finance first
    common.approvals.sla.reassignment_pools(required, given) -> list[str] # "pool:<role>"

Plan §7.2: "the request is reassigned to the pools of the roles whose key is still missing: the
missing roles in the order finance, supervisor". Timestamps are aware (AGENTS.md); a naive one is
a programming error.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from common.approvals import sla

ORDER = ("finance", "supervisor")
roles = st.lists(st.sampled_from(ORDER), min_size=1, max_size=4)
moments = st.datetimes(
    min_value=datetime(2026, 1, 1),  # noqa: DTZ001
    max_value=datetime(2030, 1, 1),  # noqa: DTZ001
).map(lambda d: d.replace(tzinfo=UTC))
spans = st.timedeltas(min_value=timedelta(minutes=1), max_value=timedelta(days=3))


@given(required=roles, given_=roles)
def test_missing_roles_are_the_required_ones_without_a_key_in_the_fixed_order(
    required: list[str], given_: list[str]
) -> None:
    got = sla.missing_roles(required, given_)
    assert got == [r for r in ORDER if r in set(required) and r not in set(given_)]
    assert len(got) == len(set(got))


@given(required=roles)
def test_every_role_is_missing_when_no_key_was_given(required: list[str]) -> None:
    assert set(sla.missing_roles(required, [])) == set(required)


@given(required=roles)
def test_nothing_is_missing_when_all_keys_were_given(required: list[str]) -> None:
    assert sla.missing_roles(required, list(required)) == []
    assert sla.reassignment_pools(required, list(required)) == []


@given(required=roles, given_=roles)
def test_the_pools_are_those_of_the_missing_roles_only(
    required: list[str], given_: list[str]
) -> None:
    pools = sla.reassignment_pools(required, given_)
    assert pools == [f"pool:{r}" for r in sla.missing_roles(required, given_)]
    assert all(
        p.removeprefix("pool:") in set(required) for p in pools
    )  # never a role that cannot decide


def test_a_finance_only_request_never_goes_to_the_supervisor_pool() -> None:
    assert sla.reassignment_pools(["finance"], []) == ["pool:finance"]
    assert sla.reassignment_pools(["supervisor"], []) == ["pool:supervisor"]
    assert sla.reassignment_pools(["finance", "supervisor"], ["finance"]) == ["pool:supervisor"]
    assert sla.reassignment_pools(["supervisor", "finance"], []) == [
        "pool:finance",
        "pool:supervisor",
    ]


@given(
    remind=moments,
    first=spans,
    second=spans,
    offset=st.timedeltas(min_value=timedelta(days=-5), max_value=timedelta(days=5)),
)
def test_the_steps_due_grow_with_time_and_come_in_order(
    remind: datetime, first: timedelta, second: timedelta, offset: timedelta
) -> None:
    due = remind + first
    now = remind + offset
    got = sla.due_steps(now, remind, due)
    if now < remind:
        assert got == []
    elif now < due:
        assert got == ["remind"]
    else:
        assert got == ["remind", "reassign"]
    later = sla.due_steps(now + second, remind, due)
    assert later[: len(got)] == got  # time never takes a step back


def test_the_boundaries_are_inclusive() -> None:
    remind, due = datetime(2026, 12, 16, 4, tzinfo=UTC), datetime(2026, 12, 16, 6, tzinfo=UTC)
    assert sla.due_steps(remind - timedelta(microseconds=1), remind, due) == []
    assert sla.due_steps(remind, remind, due) == ["remind"]
    assert sla.due_steps(due - timedelta(microseconds=1), remind, due) == ["remind"]
    assert sla.due_steps(due, remind, due) == ["remind", "reassign"]


def test_a_naive_timestamp_is_refused() -> None:
    aware = datetime(2026, 12, 16, 4, tzinfo=UTC)
    naive = datetime(2026, 12, 16, 5)  # noqa: DTZ001
    with pytest.raises(ValueError, match=r"(?i)naive|aware"):
        sla.due_steps(naive, aware, aware + timedelta(hours=2))
