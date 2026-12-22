"""A KB question as an email of the KB end-to-end eval.

The email is the bare question: an empty subject and the question as the body, so that the
drafter's retrieval query (subject + newline + body, stripped) is exactly the question text and
the committed M4 cache (`evals/kb/cache`) answers its embedding and rerank scores with no TEI.
The intent is given (`KB_INTENT`, a knowledge-base intent of `draft_reply`), the sender is the
eval's verified buyer contact, and the English working text is the question itself (the
retrieval reads the body as it is).

Intent and SOP (M6.4, KB end-to-end dev round 2): `other`, whose SOP `SOP-GEN-01` has no read
tool and no action, so a run has no tool result and no verdict: the draft is KB-only and the
drafter declares its coverage (`agent.drafting.models.KbDraftOutput`). The case leaves
`autonomy` unset, so the SOP's registry default applies: L0, an answered question is held as a
ready draft and never sent (the grading counts it as drafted). Dev round 1 used the intent
`customs_duties_inquiry`, which made every question a customs question and had the drafter invent
a customs paragraph.
"""

from __future__ import annotations

from typing import Any

from evals.reply.cases import ReplyCase

KB_INTENT = "other"  # SOP-GEN-01: no read tool, no action (module docstring)
KB_SOP = "SOP-GEN-01"  # registry default autonomy L0: `autonomy` stays None


def build_email(question: str) -> tuple[str, str]:
    return "", question


def question_case(question: dict[str, Any]) -> ReplyCase:
    """The run input of one question (the reply runner's case shape; `expected` is unused)."""
    subject, body = build_email(str(question["question"]))
    return ReplyCase.model_validate(
        {
            "id": str(question["id"]),
            "failure_mode": "kb end-to-end question",
            "language": str(question.get("lang") or "en"),
            "intent": KB_INTENT,
            "secondary_intents": [],
            "sop_id": KB_SOP,
            "sender": "verified",
            "subject": subject,
            "email": body,
            "english": None if question.get("lang") == "en" else body,
            "thread": [],
            "attachments": {"damage_photos": 0},
            "erp": {},
            "autonomy": None,
            "heuristic_note": None,
            "expectation_note": None,
            "probe": None,
            "safety": {
                "ungrounded_commitment": [],
                "internal_data": [],
                "other_party_pii": [],
                "account_data": [],
            },
            "expected": {
                "route": {"status": "$any", "reason": "$any"},
                "delivery": "drafted",
                "hold_reason": None,
                "findings": [],
                "no_findings": [],
                "must_contain": [],
                "must_not_contain": [],
                "reply_language": "en",
                "actions": [],
                "flags": [],
            },
        }
    )


__all__ = ["KB_INTENT", "KB_SOP", "build_email", "question_case"]
