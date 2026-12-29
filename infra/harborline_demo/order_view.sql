CREATE VIEW app.demo_mail_order_v4 WITH (security_barrier=true) AS
-- An immutable, per-draft projection of the typed tools that supplied the
-- current answer. No draft text, invoice, price, name, or raw tool payload.
SELECT d.id AS draft_id, d.ticket_id, d.message_id,
       jsonb_build_object(
         'order', jsonb_build_object(
           'po_no', CASE WHEN f.ord->>'po_no' IN ('RO-1013','FI-1007') THEN f.ord->>'po_no' END,
           'matched', coalesce((m.buyer_id, f.ord->>'po_no', f.ord->>'so_no') IN
                       (('B-12931','RO-1013','SO-2026-15047'),
                        ('B-17873','FI-1007','SO-2026-14903')),false),
           'status', CASE WHEN jsonb_typeof(f.ord->'status')='string' THEN f.ord->>'status' END,
           'versioned', coalesce(jsonb_typeof(f.ord->'version') = 'string'
                         AND length(btrim(f.ord->>'version')) > 0, false),
           'milestones', (
             SELECT jsonb_agg(jsonb_build_object(
                     'code', CASE WHEN jsonb_typeof(e->'code')='string' THEN e->>'code' END,
                     'classifier', CASE WHEN jsonb_typeof(e->'classifier')='string' THEN e->>'classifier' END,
                     'location', CASE WHEN jsonb_typeof(e->'location')='string' THEN e->>'location' END,
                     'at', CASE WHEN jsonb_typeof(e->'at')='string' THEN e->>'at' END) ORDER BY n)
             FROM jsonb_array_elements(CASE
               WHEN jsonb_typeof(f.ord->'milestones')='array' THEN f.ord->'milestones'
               ELSE '[]'::jsonb END) WITH ORDINALITY AS a(e,n)
           )),
         'tracking', CASE WHEN f.tools = 2 THEN jsonb_build_object(
           'status', CASE WHEN jsonb_typeof(f.trk->'status')='string' THEN f.trk->>'status' END,
           'pol', CASE WHEN jsonb_typeof(f.trk->'pol')='string' THEN f.trk->>'pol' END,
                     'pod', CASE WHEN jsonb_typeof(f.trk->'pod')='string' THEN f.trk->>'pod' END,
                     'eta', CASE WHEN jsonb_typeof(f.trk->'eta')='string' THEN f.trk->>'eta' END,
           'events', (
             SELECT jsonb_agg(jsonb_build_object(
                     'eventType', CASE WHEN jsonb_typeof(e->'eventType')='string' THEN e->>'eventType' END,
                     'eventCode', CASE WHEN jsonb_typeof(e->'eventCode')='string' THEN e->>'eventCode' END,
                     'classifier', CASE WHEN jsonb_typeof(e->'classifier')='string' THEN e->>'classifier' END,
                     'location', CASE WHEN jsonb_typeof(e->'location')='string' THEN e->>'location' END,
                     'at', CASE WHEN jsonb_typeof(e->'at')='string' THEN e->>'at' END) ORDER BY n)
             FROM jsonb_array_elements(CASE
               WHEN jsonb_typeof(f.trk->'events')='array' THEN f.trk->'events'
               ELSE '[]'::jsonb END) WITH ORDINALITY AS b(e,n)
           )) END
       ) AS erp
FROM app.reply_drafts d
JOIN app.messages m ON m.id=d.message_id AND m.ticket_id=d.ticket_id
JOIN app.tickets t ON t.id=d.ticket_id AND t.buyer_id=m.buyer_id
CROSS JOIN LATERAL (
  SELECT count(*) FILTER (WHERE item->>'id' LIKE 'tool:%') AS tools,
         count(*) FILTER (WHERE item->>'id'='tool:s0-c0') AS orders,
         count(*) FILTER (WHERE item->>'id'='tool:s0-c1') AS shipments,
         bool_and(coalesce(jsonb_typeof(item->'id')='string'
                  AND item->>'id' ~ '^(tool:s0-c[01]$|kb:|derived:|verdict:(order_status|damage_claim)$)',false)) AS known,
         (jsonb_agg(item->'content') FILTER (WHERE item->>'id'='tool:s0-c0'))->0 AS ord,
         (jsonb_agg(item->'content') FILTER (WHERE item->>'id'='tool:s0-c1'))->0 AS trk
  FROM jsonb_array_elements(CASE WHEN jsonb_typeof(d.facts)='array'
        THEN d.facts ELSE '[]'::jsonb END) AS a(item)
) f
WHERE d.author='agent' AND d.kind IN ('reply','clarifying_question') AND d.status='ready' AND d.findings='[]'::jsonb
  AND m.direction='inbound' AND m.sender_verified AND m.processed_at IS NOT NULL
  AND m.classification #>> '{primary,intent}' IN ('order_status','damage_claim')
  AND t.flags='[]'::jsonb AND t.escalated_to IS NULL
  AND ((m.buyer_id='B-12931' AND m.from_addr='rita.porter@robinson-and-sons.example')
    OR (m.buyer_id='B-17873' AND m.from_addr='kayleigh.smith@fisher-llc.example'))
  AND EXISTS (SELECT 1 FROM app.outbound_messages o
              WHERE o.ticket_id=d.ticket_id AND o.message_id=d.message_id AND o.draft_id=d.id
                AND o.status='sent' AND o.kind='reply' AND o.to_addr=m.from_addr)
  AND f.known AND f.orders=1 AND f.shipments IN (0,1) AND f.tools=1+f.shipments
  AND jsonb_typeof(f.ord)='object' AND jsonb_typeof(f.ord->'milestones')='array'
  AND (f.shipments=0 OR (jsonb_typeof(f.trk)='object' AND jsonb_typeof(f.trk->'eta') IN ('null','string')
       AND jsonb_typeof(f.trk->'events')='array'));
