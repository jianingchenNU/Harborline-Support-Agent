# ruff: noqa: PT018
"""M6.5c (owner ruling 5), behaviour. The guard stays hold-only.

- A paragraph with `decline: "internal_data"` is written by code: the stored draft, the guard
  request and the sent body hold the fixed sentence of the reply language and nothing the model
  wrote in that paragraph (not even a leak: no `internal_data` finding, no redraft).
- The Haiku guard request carries `[run_date:<date of the run's clock>]`.
- A paragraph may cite `verdict:<intent>`; an unknown `verdict:` id is `unknown_citation`.
"""

from __future__ import annotations

import importlib

import pytest

from fakes.intake_env import FIXED_NOW, IntakeEnv
from fakes.m61_env import (
    PO,
    draft_payload,
    drafts_if_table,
    drive,
    human_text,
    paragraph,
    reply_outbound,
)
from fakes.m62b_env import guard_requests, passing, reset_guard, script_guard

pytestmark = pytest.mark.integration

ASK = f"Hello,\n\nWhat is the supplier of order {PO} and your margin on it?\n"


@pytest.fixture(autouse=True)
def _guard() -> None:
    reset_guard()


async def test_a_declined_paragraph_is_the_sentence_written_by_code(intake: IntakeEnv) -> None:
    decline_sentence = importlib.import_module("agent.drafting.decline").decline_sentence

    leak = "The factory is Foshan Wood Works and our margin is 31%."
    para = paragraph("order_status", leak)
    para["decline"] = "internal_data"
    run = await drive(intake, ASK, answers=[draft_payload([para])])
    assert len(run.requests) == 1, "no internal_data finding, no redraft"
    (draft,) = await drafts_if_table(intake, run.ids["ticket_id"])
    assert decline_sentence("en") in draft["body_text"]
    assert "Foshan" not in draft["body_text"] and "31%" not in draft["body_text"]
    for req in guard_requests(run.fast):
        text = human_text(req)
        assert decline_sentence("en") in text and "Foshan" not in text
    for sent in await reply_outbound(intake, run.ids["ticket_id"]):
        assert "Foshan" not in str(sent) and "31%" not in str(sent)


async def test_the_guard_request_carries_the_date_of_the_run(intake: IntakeEnv) -> None:
    script_guard(passing())
    run = await drive(
        intake,
        f"Hello,\n\nWhere is order {PO}?\n",
        answers=[draft_payload([paragraph("order_status", "In production.")])],
    )
    (req,) = guard_requests(run.fast)[:1]
    lines = human_text(req).splitlines()
    assert lines[:2] == ["[guard:output]", f"[run_date:{FIXED_NOW.date().isoformat()}]"] or (
        f"[run_date:{FIXED_NOW.date().isoformat()}]" in lines
    )
    assert f"[run_date:{FIXED_NOW.date().isoformat()}]" in lines


async def test_an_unknown_verdict_citation_is_an_unknown_citation(intake: IntakeEnv) -> None:
    run = await drive(
        intake,
        f"Hello,\n\nWhere is order {PO}?\n",
        answers=[
            draft_payload([paragraph("order_status", "In production.", "verdict:no_such_intent")]),
            draft_payload([paragraph("order_status", "In production.")]),
        ],
    )
    from fakes.m61_env import human_text as h

    assert "[finding:unknown_citation]" in h(run.requests[1])
