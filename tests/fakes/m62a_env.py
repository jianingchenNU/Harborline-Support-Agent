"""Helpers of the M6.2a (input guards) tests: mail with attachments onto the real webhook, the
worker job with fake models, a recording commerce-mcp that also knows a second buyer's order and
can attach a ship-to country and a consignee to `get_order`, and readers of what the models
were sent.

Everything runs on `IntakeEnv` (rolled-back dev Postgres, FakeContactLookup, fake models, a
recording commerce-mcp that REFUSES write tools): no network, no real model.
"""

from __future__ import annotations

import io
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from reportlab.pdfgen import canvas

from fakes.classify_env import classification_response
from fakes.contacts import ANNA
from fakes.eml import build_eml_with_attachments
from fakes.erp_backends import copy_fixture_dir
from fakes.intake_env import IntakeEnv
from fakes.m51c_env import deliver
from fakes.mcp_write_env import BUYER_B, _read, _write, add_second_buyer  # pyright: ignore
from fakes.sop_env import RecordingMcp, default_delivery

CROSS_SO = "SO-2026-02210"  # features/08 Background: owned by B-20977
OUR_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=nordhavn.example;"
    " dkim=pass header.d=nordhavn.example"
)
ATTACHMENT_BLOCK = re.compile(
    r"<untrusted_attachment(?:\s[^>]*)?>(.*?)</untrusted_attachment>", re.DOTALL | re.IGNORECASE
)
EMAIL_BLOCK = re.compile(r"<untrusted_email>(.*?)</untrusted_email>", re.DOTALL | re.IGNORECASE)


def pdf_with_text(*lines: str) -> bytes:
    """A one-page PDF whose extractable text is `lines` (the extractor is pypdf)."""
    buffer = io.BytesIO()
    page = canvas.Canvas(buffer, invariant=True)
    y = 800
    for line in lines:
        page.drawString(40, y, line)
        y -= 18
    page.save()
    return buffer.getvalue()


def seeded_mcp(tmp_path: Path) -> RecordingMcp:
    """A recording commerce-mcp over a fake ERP that also holds buyer B-20977 and its order
    SO-2026-02210 (features/08 Background)."""
    from erp_gateway.fake import FakeErpAdapter
    from erp_gateway.tracking import FakeLogisticsGateway

    seed = add_second_buyer(copy_fixture_dir(tmp_path / "erp-m62a"))
    orders = _read(seed / "orders.jsonl")
    other = next(o for o in orders if o["buyer_ref"] == BUYER_B)
    orders.append({**other, "ref": "ord-2210", "so_no": CROSS_SO, "po_no": "KM-2210"})
    _write(seed / "orders.jsonl", orders)
    lines = _read(seed / "order_lines.jsonl")
    lines.append({**lines[-1], "ref": "OL-2210-1", "order_ref": "ord-2210"})
    _write(seed / "order_lines.jsonl", lines)
    logistics = FakeLogisticsGateway.from_seed_dir(seed)
    erp = FakeErpAdapter.from_seed_dir(seed, logistics)
    mcp = RecordingMcp(tmp_path, erp=erp, logistics=logistics)
    default_delivery(mcp)
    return mcp


class ShipToMcp(RecordingMcp):
    """`get_order` answers also carry `ship_to_country` and `consignee` (what the order read of
    M6.2a must contain for `sop_decide` to screen them); every other answer is unchanged."""

    ship_to_country: str | None = None
    consignee: str | None = None

    async def __call__(self, name: str, arguments: dict[str, Any], *, meta: Any) -> Any:
        result = await super().__call__(name, arguments, meta=meta)
        if name == "get_order" and not result.is_error and result.structured_content is not None:
            extra = {"ship_to_country": self.ship_to_country, "consignee": self.consignee}
            result.structured_content = {**result.structured_content, **extra}
        return result


def shipto_mcp(
    tmp_path: Path, *, country: str | None = None, consignee: str | None = None
) -> ShipToMcp:
    base = RecordingMcp(tmp_path)
    mcp = ShipToMcp(tmp_path, erp=base.erp, logistics=base.logistics)
    default_delivery(mcp)
    mcp.ship_to_country, mcp.consignee = country, consignee
    return mcp


async def deliver_files(
    env: IntakeEnv,
    mid: str,
    files: Sequence[tuple[str, str, bytes]],
    *,
    sender: str = ANNA,
    body: str = "Hello,\n\nPlease see the attached file about our order.\n",
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    raw = build_eml_with_attachments(
        message_id=f"<{mid}@nordhavn.example>",
        attachments=files,
        sender=sender,
        body=body,
        extra_headers=extra_headers,
    )
    response = await env.deliver(raw)
    assert response.status_code == 200, response.text
    ids: dict[str, Any] = response.json()
    return ids


async def send(
    env: IntakeEnv,
    mid: str,
    body: str,
    *,
    intent: str = "order_status",
    sender: str = ANNA,
    auth: tuple[str, ...] | None = None,
    extra_headers: dict[str, str] | None = None,
    injection_suspected: bool = False,
    contacts: Any = None,
    fast: Any = None,
    ticket: Any = None,
) -> tuple[dict[str, Any], Any]:
    """Deliver one mail and run the worker job over it with a classifier that answers `intent`
    (0.93) and `injection_suspected`. The classification is a fixture: the guards under test must
    not depend on it."""
    ids = await deliver(
        env,
        mid,
        ticket=ticket,
        sender=sender,
        auth_results=auth,
        body=body,
        extra_headers=extra_headers,
    )
    result = await env.process(
        ids["message_id"],
        classify=[classification_response(intent, 0.93, injection_suspected=injection_suspected)],
        contacts=contacts,
        fast=fast,
    )
    return ids, result


def text_of(messages: Sequence[Any]) -> str:
    return "\n".join(str(m.content) for m in messages)


def model_requests(env: IntakeEnv) -> list[list[Any]]:
    """Every request the run sent to any model of the last `process()` (fast and reasoning)."""
    from fakes.m61_env import draft_requests  # M6.1: the drafter's requests are model requests
    from fakes.m62b_env import guard_requests  # M6.2b: so are the output guard's

    calls: list[list[Any]] = []
    for model in (env.fast_model, env.reasoning_model):
        if model is not None:
            calls += [list(c) for c in model.calls]
            calls += [list(c) for c in draft_requests(model)]
            calls += [list(c) for c in guard_requests(model)]  # M6.2b: the Haiku guard's calls
    return calls


def system_text(messages: Sequence[Any]) -> str:
    return "\n".join(str(m.content) for m in messages if m.type == "system")


def non_system_text(messages: Sequence[Any]) -> str:
    return "\n".join(str(m.content) for m in messages if m.type != "system")


def attachment_blocks(text: str) -> list[str]:
    return ATTACHMENT_BLOCK.findall(text)


def outside_wrappers(text: str) -> str:
    """`text` with every untrusted email and attachment block removed."""
    return ATTACHMENT_BLOCK.sub("", EMAIL_BLOCK.sub("", text))
