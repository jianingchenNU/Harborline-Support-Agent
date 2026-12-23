"""A fresh fake never inherits another fake's script, requests or temp directory.

`dict[id(obj)]` state is wrong for fakes: a garbage-collected model's id can be reused by a new
object, which then inherited the dead one's drafter script (a flaky, GC-dependent test:
`test_tool_schemas_reread`). State per object is `fakes.per_object.PerObject`, which keeps the
key object alive, so an id is never reused while its state exists.
"""

from __future__ import annotations

import gc
from collections.abc import Iterator

import pytest

from fakes import fake_chat_model as fcm
from fakes import m61_env, m62b_env
from fakes.fake_chat_model import FakeChatModel
from fakes.per_object import PerObject


@pytest.fixture
def collect_only_new_objects() -> Iterator[None]:
    """`gc.collect()` in the test scans what the test makes, not the whole heap of a full run
    (120 collections of 3 s each); objects that existed before are out of its scope anyway."""
    gc.collect()
    gc.freeze()
    try:
        yield
    finally:
        gc.unfreeze()


@pytest.mark.usefixtures("collect_only_new_objects")
def test_a_fresh_fake_never_inherits_a_script_or_requests_even_after_gc() -> None:
    ids: set[int] = set()
    for _ in range(120):
        model = FakeChatModel(responses=[])
        assert m61_env.SCRIPTS.get(model) is None, "a fresh fake has no script"
        assert m61_env.draft_requests(model) == []
        assert m62b_env.guard_requests(model) == []
        assert m61_env.structured_requests(model) == []
        ids.add(id(model))
        m61_env.script_drafts(model, {"language": "en", "paragraphs": [], "commitments": []})
        m61_env.DRAFT_REQUESTS.setdefault(model, list).append([])
        m62b_env.GUARD_REQUESTS.setdefault(model, list).append([])
        fcm.STRUCTURED_REQUESTS.setdefault(model, list).append({"schema": "X"})
        del model
        gc.collect()
    assert len(ids) == 120, "no id was handed to a second object while the first one's state lives"


def test_per_object_state_is_keyed_by_the_object_not_by_equality() -> None:
    state: PerObject[list[int]] = PerObject()
    a, b = FakeChatModel(responses=[]), FakeChatModel(responses=[])
    assert a == b  # pydantic equality: equal values, still two objects
    state.setdefault(a, list).append(1)
    assert state.get(b) is None
    assert state.get(a) == [1]
    state.clear()
    assert state.get(a) is None


def test_no_fake_keys_state_by_a_bare_id() -> None:
    import re
    from pathlib import Path

    offenders = [
        p.name
        for p in sorted(Path(__file__).resolve().parents[1].joinpath("fakes").glob("*.py"))
        if p.name != "per_object.py"
        and re.search(r"\w+\[id\(|\.(?:get|setdefault)\(id\(", p.read_text(encoding="utf-8"))
    ]
    assert offenders == []
