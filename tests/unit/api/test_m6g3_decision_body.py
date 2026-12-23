"""M6 gate 3: the free texts of a decision are storable, and bounded where the database is
(DecisionBody.comment: the database CHECK allows 1,000 characters)."""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from pydantic import ValidationError


def body(**over: Any) -> Any:
    model = importlib.import_module("api.approvals.service").DecisionBody
    return model.model_validate({"decision": "approve", "revision": 1, **over})


def test_a_comment_of_1000_characters_is_accepted() -> None:
    assert len(body(comment="x" * 1000).comment) == 1000


def test_a_comment_of_1001_characters_is_refused() -> None:
    with pytest.raises(ValidationError):
        body(comment="x" * 1001)


@pytest.mark.parametrize("field", ["reply_text", "comment"])
@pytest.mark.parametrize("bad", ["a\x00b", "\udc80"])
def test_a_nul_or_a_lone_surrogate_is_refused_in_both_texts(field: str, bad: str) -> None:
    with pytest.raises(ValidationError):
        body(**{field: bad})
