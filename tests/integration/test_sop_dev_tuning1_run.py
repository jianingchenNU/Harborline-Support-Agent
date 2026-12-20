# ruff: noqa: PT018
"""SOP dev tuning 1, end to end: what the models of one run are actually given.

- `sop_extract` calls `with_structured_output` with the schema of THIS call's wanted facts
  (the facts named in its "Facts to fill:" line), never the untyped `facts: dict`;
- the eval harness's request capture (`outcome.requests`, what the outsider-text check reads)
  holds the new gather system text (the tool named for each fact to look up).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from fakes.fake_chat_model import FakeChatModel
from fakes.intake_env import IntakeEnv
from fakes.m52_env import run_mail
from fakes.sop_env import FINISH, RecordingMcp, call
from fakes.sop_eval_env import perfect_model, raw_case

pytestmark = pytest.mark.integration


@pytest.fixture
def mcp(tmp_path: Path) -> RecordingMcp:
    return RecordingMcp(tmp_path)


async def test_extraction_gets_a_schema_naming_exactly_the_facts_to_fill(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await run_mail(
        intake,
        mcp,
        mid="dt1-extract",
        intent="order_modification",
        facts={"requested_change": "Please change the quantity", "change_kind": "qty"},
        script=[call("get_order", ref="NH-4471"), FINISH],
        body="Please change the quantity on NH-4471.\n",
    )
    model = run.model
    assert len(model.extract_calls) == 1
    system = str(model.extract_calls[0][0].content)
    wanted = re.search(r"Facts to fill: (.*)", system)
    assert wanted is not None
    names = {n.strip() for n in wanted.group(1).split(",")}
    extraction = [s for s in model.structured_schemas if "facts" in getattr(s, "model_fields", {})]
    assert len(extraction) == 1
    root = extraction[0].model_json_schema()
    facts = root["properties"]["facts"]
    facts = root["$defs"][facts["$ref"].rsplit("/", 1)[-1]] if "$ref" in facts else facts
    assert set(facts["properties"]) == names
    assert facts["additionalProperties"] is False


async def test_the_eval_request_capture_holds_the_fx_line_of_the_new_system_text(
    intake: IntakeEnv, tmp_path: Path
) -> None:
    import importlib

    raw = raw_case("sd-05")
    case = importlib.import_module("evals.sop.cases").SopCase.model_validate(raw)
    model: FakeChatModel = perfect_model(raw)
    outcome = await importlib.import_module("evals.sop.runner").run_case(
        case, intake=intake, models={"fast": model, "reasoning": model}, tmp_path=tmp_path
    )
    first_gather = outcome.requests[0]
    assert "get_fx_rate" in first_gather and "no date" in first_gather
