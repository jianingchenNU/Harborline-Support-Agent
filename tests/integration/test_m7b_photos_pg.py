# ruff: noqa: F811, F401
"""M7b.1: the buyer's photos (features/15 "An approver sees the photo the buyer sent")."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from agent.normalize.attachments import attachment_key
from fakes.attachments import fixture_bytes
from fakes.m7b5_env import add_message, add_ticket, insert
from fakes.m54b_env import Env
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration
JPEG = fixture_bytes("damage_photo_1.jpg")
SUMMARY = {"category": "damage", "description": "A crushed carton"}


async def add_file(
    env: Env, ticket: uuid.UUID, message: uuid.UUID, data: bytes = JPEG, **values: Any
) -> uuid.UUID:
    """An attachment with its bytes in the store."""
    sha256 = uuid.uuid4().hex
    await env.store.put(attachment_key(ticket, sha256), data, content_type="")
    row = {"filename": "cups.jpg", "mime": "image/jpeg", "size": len(data), "sha256": sha256}
    return await insert(env, "attachments", message_id=message, **{**row, **values})


def url(ticket: uuid.UUID, attachment: uuid.UUID) -> str:
    return f"/v1/tickets/{ticket}/attachments/{attachment}/image"


async def test_an_approver_gets_the_photo_of_the_request(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await add_file(env, req.ticket_id, req.message_id, vision_summary=SUMMARY)
    approval = (await env.call(sam, "GET", f"/v1/approvals/{req.id}")).json()
    (photo,) = approval["photos"]
    assert photo["summary"] == SUMMARY
    resp = await env.call(sam, "GET", url(req.ticket_id, uuid.UUID(photo["attachment_id"])))
    assert (resp.status_code, resp.content) == (200, JPEG)
    wanted = {
        "content-type": "image/jpeg",
        "x-content-type-options": "nosniff",
        "cache-control": "no-store",
        "content-security-policy": "default-src 'none'; sandbox",
        "cross-origin-resource-policy": "same-origin",
    }
    assert {name: resp.headers[name] for name in wanted} == wanted


async def test_the_type_comes_from_the_content(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket = await add_ticket(env)
    message = await add_message(env, ticket)
    gif = await add_file(env, ticket, message, b"GIF89a...", mime="image/jpeg")
    resp = await env.call(lee, "GET", url(ticket, gif))
    assert resp.headers["content-type"] == "image/gif"
    page = await add_file(env, ticket, message, b"<script>alert(1)</script>", mime="image/png")
    resp = await env.call(lee, "GET", url(ticket, page))
    assert (resp.status_code, resp.json()) == (404, {"error": "not_found"})


async def test_who_and_what_gets_no_photo(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, other = await add_ticket(env), await add_ticket(env)
    message = await add_message(env, ticket)
    photo = await add_file(env, ticket, message)
    quarantined = await add_file(env, ticket, message, quarantined=True)
    assert (await env.call(lee, "GET", url(ticket, photo))).status_code == 200
    signed_out = await env.call(None, "GET", url(ticket, photo))
    assert (signed_out.status_code, signed_out.json()) == (401, {"error": "unauthenticated"})
    for path in (url(ticket, quarantined), url(other, photo), url(ticket, uuid.uuid4())):
        resp = await env.call(lee, "GET", path)
        assert (resp.status_code, resp.json()) == (404, {"error": "not_found"})
