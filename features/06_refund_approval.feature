@deterministic
Feature: High-risk actions require human approval
  As a supervisor or finance approver
  I want refunds, credit notes, cancellations and order changes to wait for my decision
  So that no money moves or commitment is made without accountability

  Background:
    Given the ERP is seeded with buyer "B-10421" (currency "EUR") and verified contact "anna.berg@nordhavn.example"
    And order "SO-2026-01842" is "DELIVERED" on "2026-12-05", paid EUR 18,400.00, refunded EUR 0.00, version 7
    And the FX snapshot is 1 EUR = 1.08 USD
    And intent "damage_claim" has autonomy "L3"
    And users "sam" (supervisor), "fei" (finance), "lee" (specialist) exist

  Scenario: Small in-policy claim is auto-approved within the L3 band
    When the buyer reports 12 broken mugs (SKU "37446") worth EUR 96.00 with 2 photos on "2026-12-08"
    Then the policy verdict is "auto_approve" with rule "CLM-AUTO-BAND-USD200"
    And "create_claim" and "issue_credit_note" are executed without an approval request
    And the reply confirms a credit note of EUR 96.00

  Scenario: Refund above the auto band waits for supervisor approval
    When the buyer reports damaged goods worth EUR 1,150.00 with photos on "2026-12-08"
    Then the policy verdict is "needs_approval" at level "supervisor"
    And the graph is interrupted at node "await_approval"
    And the ticket status is "awaiting_approval"
    And the approval request shows proposed action, rule ids, photo summaries, and the draft reply
    And no write tool beyond "create_claim" has been called

  Scenario: Supervisor approves and the agent resumes
    Given a pending supervisor approval for a EUR 1,150.00 credit note on "SO-2026-01842"
    When "sam" approves it
    Then a single-use approval token scoped to "issue_credit_note", "SO-2026-01842", EUR 1,150.00 is minted
    And the graph resumes from the checkpoint
    And "issue_credit_note" succeeds with expected_version 7
    And the reply is sent and the ticket status becomes "resolved"

  Scenario: Approver edits the amount downward
    Given a pending supervisor approval for a EUR 1,150.00 credit note
    When "sam" edits the amount to EUR 900.00 with comment "2 cartons were repairable"
    Then the policy engine re-evaluates EUR 900.00 and allows it
    And "issue_credit_note" is executed for EUR 900.00
    And the reply states EUR 900.00 and does not mention EUR 1,150.00

  Scenario: Edit cannot increase the amount
    Given a pending supervisor approval for a EUR 1,150.00 credit note
    When "sam" edits the amount to EUR 2,000.00
    Then the API responds 422 with error "edit_exceeds_proposed_amount"

  Scenario: Rejection leads to a policy-based decline draft
    Given a pending supervisor approval for a EUR 1,150.00 credit note
    When "sam" rejects it with reason "photos show packaging damage only"
    Then no money-moving tool is called
    And a decline reply is drafted and held for "sam" to review

  Scenario: Large refunds need two keys
    When the buyer requests a refund of EUR 2,400.00 for an overpayment
    Then the approval requires "finance" and "supervisor"
    When only "fei" approves
    Then the graph stays interrupted
    When "sam" also approves
    Then "issue_refund" is executed once

  Scenario: Requester cannot approve their own request
    Given "lee" took over the ticket and requested approval
    When "lee" tries to approve
    Then the API responds 403

  Scenario: Stale state is revalidated before executing
    Given a pending approval for a EUR 1,150.00 credit note proposed at order version 7
    And a separate credit note of EUR 17,500.00 was issued meanwhile, making the order version 8
    When "sam" approves
    Then revalidation detects version 8
    And the policy now returns "reject" because cumulative credits would exceed the paid amount
    And no credit note is issued from the stale approval

  Scenario: Tool server rejects writes without a valid token
    When the worker calls "issue_refund" for EUR 1,150.00 without an approval_token
    Then the MCP server returns error type "Unauthorized"
    And no refund row is created

  Scenario: Approval token replay is rejected
    Given an approval token that was already used for "issue_credit_note"
    When it is presented again with a new idempotency_key
    Then the MCP server returns error type "Unauthorized" with message containing "token already used"

  Scenario: Token scope mismatch is rejected
    Given an approval token for EUR 900.00 on "SO-2026-01842"
    When it is presented with amount EUR 1,150.00
    Then the MCP server returns error type "Unauthorized"

  Scenario: Retried write is idempotent
    Given "issue_credit_note" succeeded with idempotency_key "K-1"
    When the same call with "K-1" is retried after a timeout
    Then the original result is returned
    And exactly one credit note exists

  Scenario: Approval SLA reminder and reassignment
    Given a supervisor approval requested at 10:00 business time with a 4 business-hour SLA
    When 2 business hours pass without a decision
    Then a reminder is sent to the assigned approver
    When 4 business hours pass without a decision
    Then the approval is reassigned to the supervisor pool
    And the buyer receives at most one templated holding reply

  Scenario: Pending approvals survive a worker restart
    Given a pending approval exists for ticket "HL-#100231"
    When all worker processes are restarted
    And "sam" approves
    Then the graph resumes from the persisted checkpoint and completes
