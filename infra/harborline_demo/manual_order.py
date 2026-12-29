"""Resolve an order identity for a fresh, buyer-scoped read after a demo takeover.

Only the worker can inspect the original agent tool records. The V4 listener view
correctly excludes tickets flagged human_requested. Keep that boundary unchanged.
"""

from __future__ import annotations

import re

# Same closed set as order_view.sql. Neither the envelope nor the buyer mapping
# can nominate an order without a corresponding versioned get_order result.
ORDERS = {
    "RO-1013": ("SO-2026-15047", "B-12931", "rita.porter@robinson-and-sons.example"),
    "FI-1007": ("SO-2026-14903", "B-17873", "kayleigh.smith@fisher-llc.example"),
}
_MID = re.compile(r"<live-([0-9a-f]{40})@harborline\.example>")

# Retain even invalid inbound messages and duplicate current drafts: either
# invalidates the chain. Project no previous text, shipment status, dates, prices,
# raw tool records or personal information into the reply checker.
_HISTORY = """
SELECT m.id, m.message_id, m.in_reply_to, m.subject,
  (t.buyer_id=:buyer AND t.contact_id=:contact AND t.escalated_to IS NULL
   AND t.flags IN ('[]'::jsonb, '["human_requested"]'::jsonb)
   AND m.sender_verified AND m.buyer_id=t.buyer_id AND m.contact_id=t.contact_id
   AND m.channel='email' AND m.processed_at IS NOT NULL AND m.from_addr=:sender
   AND m.auth_results->'verified'='true'::jsonb AND m.auth_results->>'address'=m.from_addr
   AND (m.classification->'injection_suspected'='false'::jsonb OR h.human)) AS trusted,
  h.human, m.classification #>> '{primary,intent}' AS intent,
  d.id IS NOT NULL AS draft, o.id IS NOT NULL AS sent,
  (d.ticket_id=t.id AND d.author='agent' AND d.edited_by IS NULL
   AND d.kind IN ('reply','clarifying_question') AND d.findings='[]'::jsonb
   AND ((d.status='held' AND o.id IS NULL) OR
        (d.status='ready' AND o.ticket_id=t.id AND o.draft_id=d.id AND o.status='sent'
         AND o.sent_at IS NOT NULL AND o.to_addr=m.from_addr))) AS checked,
  ((d.facts IS NULL OR jsonb_typeof(d.facts)='array') AND f.invalid=0
   AND (f.tools IS NULL OR f.conflicts=0)) AS facts_ok,
  coalesce(f.tools, '[]'::jsonb) AS tools
FROM app.messages m JOIN app.tickets t ON t.id=m.ticket_id
LEFT JOIN app.reply_drafts d ON d.message_id=m.id AND d.status<>'superseded'
LEFT JOIN app.outbound_messages o ON o.message_id=m.id AND o.kind='reply'
CROSS JOIN LATERAL (
  SELECT m.classification IS NULL AND t.flags='["human_requested"]'::jsonb
    AND EXISTS (SELECT 1 FROM app.ticket_events e WHERE e.ticket_id=t.id
      AND e.type IN ('ticket.status_changed','ticket.review_requested')
      AND e.payload->>'reason'='human_requested' AND e.payload->>'message_id'=m.id::text)
    AS human
) h
CROSS JOIN LATERAL (
  SELECT count(*) FILTER (WHERE NOT coalesce(
      jsonb_typeof(item->'id')='string' AND item ? 'content'
      AND item->>'id' ~ '^(tool:|kb:|derived:|verdict:|not_found:)', false)) AS invalid,
    count(*) FILTER (WHERE
      item->>'id' !~ '^(tool:|kb:|derived:|verdict:(order_status|damage_claim)$)'
      OR (item->>'id' LIKE 'tool:%' AND item->'content' ? 'buyer_id'
          AND item->'content'->>'buyer_id' IS DISTINCT FROM m.buyer_id)) AS conflicts,
    jsonb_agg(jsonb_build_object(
        'id', item->>'id', 'po', item->'content'->'po_no', 'so', item->'content'->'so_no',
        'order', coalesce(jsonb_typeof(item->'content'->'version')='string'
            AND length(btrim(item->'content'->>'version'))>0
            AND jsonb_typeof(item->'content'->'milestones')='array', false),
        'tracking', coalesce(jsonb_typeof(item->'content'->'events')='array'
            AND jsonb_typeof(item->'content'->'eta') IN ('null','string'), false)))
      FILTER (WHERE item->>'id' LIKE 'tool:%') AS tools
  FROM jsonb_array_elements(CASE WHEN jsonb_typeof(d.facts)='array'
      THEN d.facts ELSE '[]'::jsonb END) AS a(item)
) f
WHERE m.ticket_id=:ticket AND m.direction='inbound'
ORDER BY m.received_at, {sequence}
LIMIT 21
"""


def _require(ok):
    if not ok:
        raise ValueError("unverified_manual_order")


def _resolve(rows, ticket, message) -> tuple[str, str] | None:
    _require(
        1 <= len(rows) <= 20
        and ticket.id == message.ticket_id
        and message.sender_verified is True
        and ticket.buyer_id == message.buyer_id
        and ticket.contact_id
        and ticket.contact_id == message.contact_id
        and rows[-1]["id"] == message.id
        and rows[-1]["message_id"] == message.message_id
    )
    expected = next(
        (
            ref
            for ref, (_, buyer, sender) in ORDERS.items()
            if buyer == ticket.buyer_id and sender == message.from_addr
        ),
        None,
    )
    _require(expected is not None)
    parent = None
    found = None
    for row in rows:
        mid = _MID.fullmatch(row["message_id"] or "")
        _require(
            row["trusted"] is True
            and mid
            and row["subject"] == f"Live email demo | {expected} | {mid[1][:8]}"
            and row["in_reply_to"] == parent
            and row["facts_ok"] is True
            and (not row["human"] or not row["draft"])
            and (not row["sent"] or row["draft"])
        )
        parent = row["message_id"]
        tools = row["tools"]
        if not tools:
            continue
        _require(
            row["draft"]
            and row["checked"] is True
            and (row["sent"] or row["id"] == message.id)
            and row["intent"] in ("order_status", "damage_claim")
            and 1 <= len(tools) <= 2
        )
        by_id = {tool["id"]: tool for tool in tools}
        _require(
            len(by_id) == len(tools)
            and "tool:s0-c0" in by_id
            and by_id.keys() <= {"tool:s0-c0", "tool:s0-c1"}
        )
        order = by_id["tool:s0-c0"]
        identity = (order["po"], order["so"])
        _require(
            order["order"] is True
            and order["tracking"] is False
            and identity == (expected, ORDERS[expected][0])
            and (found is None or found == identity)
        )
        if tracking := by_id.get("tool:s0-c1"):
            _require(
                tracking["tracking"] is True
                and tracking["order"] is False
                and tracking["po"] is None
                and tracking["so"] is None
            )
        found = identity
    return found


async def verified_order(session, ticket, message) -> tuple[str, str] | None:
    """Return just (PO, SO) or no order on a clean thread. Reject unsafe evidence."""
    from sqlalchemy import text

    from agent.message_order import MESSAGE_SEQ

    result = await session.execute(
        text(_HISTORY.replace("{sequence}", MESSAGE_SEQ)),
        {
            "ticket": ticket.id,
            "buyer": ticket.buyer_id,
            "contact": ticket.contact_id,
            "sender": message.from_addr,
        },
    )
    return _resolve(result.mappings().all(), ticket, message)
