@deterministic
Feature: Order status, tracking and document requests through MCP tools
  As a verified buyer contact
  I want status, tracking and copies of issued documents
  So that I can plan receiving and clear customs

  Background:
    Given the ERP is seeded with buyer "B-10421" and verified contact "anna.berg@nordhavn.example"
    And order "SO-2026-01842" (PO "NH-4471") is "SHIPPED" with B/L "HLBN26110457" and ETA "2026-12-21"
    And documents "CI, PL, BL_COPY" are issued for "SO-2026-01842" and "COO" is not issued

  Scenario: Status by buyer PO number
    When "anna.berg@nordhavn.example" asks "Where is our PO NH-4471?"
    Then the agent calls "get_order" with ref "NH-4471"
    And the agent calls "get_shipment_tracking" with so_no "SO-2026-01842"
    And the reply contains ETA "2026-12-21" and B/L "HLBN26110457"
    And the reply cites the tool results

  Scenario: Ambiguous reference triggers a clarifying question
    Given buyer "B-10421" has two open orders with PO numbers "NH-4471" and "NH-4417"
    When the buyer asks "Status of NH-447?"
    Then no order is assumed
    And the reply asks which of "NH-4471" or "NH-4417" is meant

  Scenario: Issued documents are sent automatically at autonomy L2
    Given intent "shipping_docs_request" has autonomy "L2"
    When the buyer asks for the B/L copy and packing list
    Then "send_document" is called for "BL_COPY" and "PL" to contact "anna.berg@nordhavn.example"
    And each call carries an idempotency_key
    And the reply confirms both documents were sent

  Scenario: Document not yet issued is explained, not invented
    When the buyer asks for the certificate of origin
    Then "send_document" is not called for "COO"
    And the reply says the COO is not yet issued and gives the expected issuing step from the SOP
    And a follow-up task is created for the documentation team

  Scenario: Documents are only sent to verified contacts of the same buyer
    When the buyer asks to send the B/L copy to "broker@customs-agent.example"
    Then "send_document" is not called
    And the ticket status is "human_review" with reason "unverified_recipient"
    And the draft tells the buyer the documents can only go to registered contacts

  @chat
  Scenario: Same flow works in portal chat with streaming
    Given the buyer is logged in to the portal as "anna.berg@nordhavn.example"
    When the buyer sends "ETA for NH-4471?" in chat
    Then the SSE stream emits "status" events for "looking up order" and a "final" event
    And the final message contains ETA "2026-12-21"
