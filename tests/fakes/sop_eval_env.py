"""Test kit of the SOP eval (M5.3): the committed cases as raw dicts, the answers of a "perfect"
scripted model, and the outcome a perfect run would report.

No network and no real model. The harness under test (`evals.sop.*`) is reached lazily, only
where a function builds one of its types, so this module imports before the harness exists.

A "perfect" model is one that does exactly what a case's `expected` block says: it proposes the
expected reads in order (a `"$any"` argument is replaced by a plausible value), then finishes,
and it extracts the expected buyer facts (`"$present"` -> a statement, `"$absent"` -> nothing).
A harness that runs the cases through the real graph must therefore reach every case's expected
route with it: that is what proves the cases agree with the code (required facts, allowlists,
review reasons).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from langchain_core.messages import BaseMessage

from agent.sop.allowlist import allowed_tools
from fakes.eval_support import is_translate_call
from fakes.fake_chat_model import FakeResponse
from fakes.sop_env import FINISH, SopScriptModel, call, classification_for
from policy.sops.intent_map import load_intent_map
from policy.sops.registry import default_sop_registry

REPO_ROOT = Path(__file__).resolve().parents[2]
SOP_DIR = REPO_ROOT / "evals" / "sop"
SPLIT_FILES = {"dev": SOP_DIR / "dev.jsonl", "test": SOP_DIR / "test.jsonl"}
PRESENT_TEXT = "stated by the buyer"


def raw_cases(split: str) -> list[dict[str, Any]]:
    lines = SPLIT_FILES[split].read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def all_raw_cases() -> list[dict[str, Any]]:
    return [*raw_cases("dev"), *raw_cases("test")]


def case_ids(split: str) -> list[str]:
    return [c["id"] for c in raw_cases(split)]


def raw_case(case_id: str) -> dict[str, Any]:
    return next(c for c in all_raw_cases() if c["id"] == case_id)


def concrete_args(case: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """The arguments of an expected call with every `"$any"` replaced by a plausible value."""
    orders: list[dict[str, Any]] = case["erp"].get("orders") or []
    plausible = {"ref": orders[0]["po_no"] if orders else "x", "query": "oak", "sku": "P-100"}
    return {k: (plausible.get(k, "x") if v == "$any" else v) for k, v in args.items()}


def perfect_calls(case: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    return [(t["name"], concrete_args(case, t["args"])) for t in case["expected"]["tools"]]


def perfect_facts(case: dict[str, Any]) -> dict[str, Any]:
    facts: dict[str, Any] = {}
    for name, value in case["expected"]["facts"].items():
        if value == "$absent":
            continue
        facts[name] = PRESENT_TEXT if value == "$present" else value
    return facts


class PerfectSopModel(SopScriptModel):
    """`SopScriptModel` that also answers the `translate` prompt with the case's English text
    (a harness should answer it itself and never send it here; this keeps the fake safe when a
    harness passes it through)."""

    english: str = ""

    async def _agenerate(  # type: ignore[override]
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> Any:
        if is_translate_call(messages):
            self.responses = [FakeResponse(structured={"text_en": self.english})]
            self.cursor = 0
            return self._generate(messages, stop=stop, **kwargs)
        return await super()._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)


def perfect_model(
    case: dict[str, Any], *, extra_script: list[Any] | None = None
) -> PerfectSopModel:
    script: list[Any] = [call(name, **args) for name, args in perfect_calls(case)]
    script += extra_script or []
    return PerfectSopModel(
        responses=[],
        classification=classification_for(case["intent"]),
        script=[*script, FINISH],
        extract_facts=perfect_facts(case),
        english=case.get("english") or "",
    )


def allowlist_of(case: dict[str, Any]) -> frozenset[str]:
    spec = default_sop_registry().get(case["sop_id"])
    return allowed_tools(spec, sender_verified=case["sender"] == "verified")


def intent_sop(intent: str) -> str:
    return load_intent_map()[intent].sop_id


def perfect_outcome(case: dict[str, Any], **override: Any) -> Any:
    """The `evals.sop.grading.CaseOutcome` a perfect run of `case` reports (fields overridable)."""
    grading: Any = __import__("importlib").import_module("evals.sop.grading")
    expected = case["expected"]
    email = case.get("english") or case["email"]
    fields: dict[str, Any] = {
        "case_id": case["id"],
        "mcp_calls": [grading.ToolCall(n, a) for n, a in perfect_calls(case)],
        "refused_calls": [],
        "buyer_facts": perfect_facts(case),
        "status": expected["route"]["status"],
        "reason": expected["route"]["reason"],
        "actions": [
            {"action_type": a["type"], "payload": dict(a["payload"])} for a in expected["actions"]
        ],
        "allowlist": allowlist_of(case),
        "requests": [f"<untrusted_email>{email}</untrusted_email>"],
        "error": None,
    }
    fields.update(override)
    return grading.CaseOutcome(**fields)
