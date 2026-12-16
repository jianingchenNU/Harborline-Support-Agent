# ruff: noqa: PT018
"""The outbound-mail port is the only way mail may leave the system (owner item F)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from uuid import uuid4

from fakes.agent_api import agent_module
from fakes.outbound import RecordingOutboundMail

REPO = Path(__file__).resolve().parents[3]
SENDER_IMPORT = re.compile(
    r"^\s*(?:import\s+(?:smtplib|aiosmtplib|email\.mime)|"
    r"from\s+(?:smtplib|aiosmtplib|email\.mime)\b|from\s+email\s+import\s+[^#\n]*\bmime\b)",
    re.MULTILINE,
)


def _is_outbound_adapter(path: Path) -> bool:
    return path.parent.name == "agent" and path.name.startswith("outbound")


def test_no_module_imports_a_mail_sender_outside_the_outbound_adapter() -> None:
    offenders: list[str] = []
    for root in ("apps", "packages"):
        for path in sorted((REPO / root).rglob("*.py")):
            if ".venv" in path.parts or "node_modules" in path.parts or _is_outbound_adapter(path):
                continue
            if SENDER_IMPORT.search(path.read_text(encoding="utf-8", errors="replace")):
                offenders.append(str(path.relative_to(REPO)))
    assert offenders == []


def test_the_scanner_would_catch_a_sender_import() -> None:
    for line in ("import smtplib", "from aiosmtplib import send", "from email.mime.text import X"):
        assert SENDER_IMPORT.search(line), line


async def test_the_recording_fake_satisfies_the_port() -> None:
    outbound: Any = agent_module("outbound")
    fake = RecordingOutboundMail()
    mail = outbound.OutboundEmail(
        to="anna.berg@nordhavn.example",
        subject="Re: Your shipment",
        body_text="Hello",
        in_reply_to=None,
        ticket_id=uuid4(),
    )
    message_id = await fake.send(mail)
    assert isinstance(message_id, str) and message_id
    assert fake.sent == [mail]
