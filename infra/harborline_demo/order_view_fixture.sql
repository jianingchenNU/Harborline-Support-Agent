-- Minimal types copied from the 4 mapped entities in common.{tickets,approvals}.models.
CREATE ROLE app NOLOGIN;
CREATE ROLE app_listener NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
CREATE SCHEMA app AUTHORIZATION app;
SET ROLE app;
CREATE TABLE app.tickets (
 id uuid PRIMARY KEY, ticket_no bigint NOT NULL UNIQUE, status text NOT NULL,
 status_reason text, flags jsonb NOT NULL DEFAULT '[]', buyer_id text, escalated_to text,
 assignee_id text
);
CREATE TABLE app.messages (
 id uuid PRIMARY KEY, ticket_id uuid REFERENCES app.tickets(id) NOT NULL,
 message_id text UNIQUE NOT NULL, in_reply_to text, direction text NOT NULL,
 from_addr text NOT NULL, to_addrs jsonb NOT NULL DEFAULT '[]',
 body_text text, processed_at timestamptz, sender_verified boolean NOT NULL DEFAULT false,
 buyer_id text, classification jsonb, channel text NOT NULL DEFAULT 'email',
 subject text, received_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE app.reply_drafts (
 id uuid PRIMARY KEY, ticket_id uuid REFERENCES app.tickets(id) NOT NULL,
 message_id uuid REFERENCES app.messages(id) NOT NULL,
 author text NOT NULL, status text NOT NULL, kind text NOT NULL, body_text text NOT NULL,
 findings jsonb NOT NULL DEFAULT '[]', facts jsonb, version integer NOT NULL DEFAULT 1,
 created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(message_id,version)
);
CREATE TABLE app.outbound_messages (
 id uuid PRIMARY KEY, ticket_id uuid REFERENCES app.tickets(id) NOT NULL,
 message_id uuid REFERENCES app.messages(id) NOT NULL,
 draft_id uuid REFERENCES app.reply_drafts(id) UNIQUE, to_addr text NOT NULL,
 status text NOT NULL, kind text NOT NULL, sent_at timestamptz DEFAULT now()
);
RESET ROLE;
-- Original column grants from private/stack.py. The same SQL was used by paired/deploy.py.
GRANT CONNECT ON DATABASE harborline_demo TO app_listener;
GRANT USAGE ON SCHEMA app TO app_listener;
GRANT SELECT (id,ticket_no,status,status_reason,flags,buyer_id,escalated_to) ON app.tickets TO app_listener;
GRANT SELECT (id,ticket_id,message_id,in_reply_to,direction,from_addr,to_addrs,body_text,processed_at,sender_verified,buyer_id,classification) ON app.messages TO app_listener;
GRANT SELECT (id,ticket_id,message_id,draft_id,to_addr,status,kind) ON app.outbound_messages TO app_listener;
GRANT SELECT (id,ticket_id,message_id,author,status,kind,body_text,findings) ON app.reply_drafts TO app_listener;
SET ROLE app;
INSERT INTO app.tickets (id,ticket_no,status,buyer_id)
VALUES ('00000000-0000-0000-0000-000000000001',100000,'resolved','B-12931');
INSERT INTO app.messages (id,ticket_id,message_id,in_reply_to,direction,from_addr,to_addrs,body_text,processed_at,sender_verified,buyer_id,subject,classification)
VALUES
 ('00000000-0000-0000-0000-000000000002','00000000-0000-0000-0000-000000000001',
  '<live-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa@harborline.example>',NULL,'inbound',
  'rita.porter@robinson-and-sons.example','["support@harborline.example"]',
  'Has PO RO-1013 shipped?',now(),true,'B-12931','Live email demo | RO-1013 | aaaaaaaa',
  '{"primary":{"intent":"order_status","confidence":0.98},"secondary":[],"entities":{"amounts":[]},"urgency":"normal","injection_suspected":false}'),
 ('00000000-0000-0000-0000-000000000003','00000000-0000-0000-0000-000000000001',
  '<reply@harborline.example>','<live-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa@harborline.example>','outbound',
  'support@harborline.example','["rita.porter@robinson-and-sons.example"]','Draft text not read for facts.',now(),false,NULL,NULL,NULL);
INSERT INTO app.reply_drafts(id,ticket_id,message_id,author,status,kind,body_text)
VALUES ('00000000-0000-0000-0000-000000000004','00000000-0000-0000-0000-000000000001',
  '00000000-0000-0000-0000-000000000002','agent','ready','reply','Draft text not read for facts.');
INSERT INTO app.outbound_messages(id,ticket_id,message_id,draft_id,to_addr,status,kind)
VALUES ('00000000-0000-0000-0000-000000000005','00000000-0000-0000-0000-000000000001',
  '00000000-0000-0000-0000-000000000002','00000000-0000-0000-0000-000000000004',
  'rita.porter@robinson-and-sons.example','sent','reply');
RESET ROLE;
