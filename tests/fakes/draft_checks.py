"""The code checks of a draft (`agent.drafting.guard.code_findings`) on one paragraph, with a run
that authorises EUR 96.00."""

from __future__ import annotations

import importlib
from typing import Any

from fakes.lang import lang_of


def mod(name: str) -> Any:
    return importlib.import_module(name)


def checks(findings: Any) -> set[str]:
    return {f.check if hasattr(f, "check") else f["check"] for f in findings}


def build(text: str) -> Any:
    models = mod("agent.drafting.models")
    return models.DraftOutput(
        language=lang_of(text),
        paragraphs=[
            models.Paragraph(
                subtask="order_status", text=text, citations=["tool:s0-c0"], decline=None
            )
        ],
        commitments=[],
        handoff=None,
    )


def evidence(**kw: Any) -> Any:
    return mod("guards.output").evidence_from(
        verdicts=[
            {
                "decision": "auto_approve",
                "computed": {"eligible_amount": {"amount_minor": 9600, "currency": "EUR"}},
            }
        ],
        tools=[
            {"eta": "2026-12-24T08:00:00Z", "totals": {"amount_minor": 115000, "currency": "EUR"}}
        ],
        **kw,
    )


def run_checks(body: str, **kw: Any) -> Any:
    args: dict[str, Any] = {
        "output": build(body),
        "body": body,
        "target_language": lang_of(body),
        "subtasks": ["order_status"],
        "known_ids": {"tool:s0-c0", "kb:returns:v1:1"},
        "evidence": evidence(),
        "source_text": "The order SO-2026-01842 ships DAP to Aarhus.",
        "recipient": "anna.berg@nordhavn.example",
        "own_domains": ("harborline.example",),
        "restricted": False,
    }
    args.update(kw)
    return mod("agent.drafting.guard").code_findings(**args)
