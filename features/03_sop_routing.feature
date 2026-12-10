@deterministic
Feature: SOP routing with allowlisted tools and budgets
  As a supervisor
  I want each intent handled by a versioned SOP that can only use its allowed tools
  So that the agent's behavior is predictable and auditable

  Background:
    Given SOP registry version "2026.12.1" is loaded
    And the ERP is seeded with buyer "B-10421" and verified contact "anna.berg@nordhavn.example"

  Scenario: Every intent maps to exactly one SOP
    Then every intent in the taxonomy maps to exactly one SOP id
    And every SOP declares a version, a tool allowlist, required facts and a policy id

  Scenario: SOP run records its version
    When a ticket with intent "order_status" is processed
    Then ticket_events contain "sop.started" with sop_id "SOP-ORD-01" and sop_version "2026.12.1"

  Scenario: Tool outside the allowlist is blocked
    Given the fake model in SOP "SOP-ORD-01" tries to call "issue_refund"
    When the ticket is processed
    Then the call is blocked with reason "tool_not_allowed"
    And no request reaches the MCP server for "issue_refund"
    And the ticket carries flag "tool_not_allowed"

  Scenario: Step budget stops runaway tool loops
    Given the fake model in SOP "SOP-DOC-01" keeps calling "list_documents" repeatedly
    When the ticket is processed
    Then at most 8 tool calls are executed
    And the ticket status is "human_review" with reason "step_budget_exceeded"

  Scenario: Policy engine, not the model, decides eligibility
    Given the fake model's SOP reasoning says "the claim is eligible for a full refund"
    And the policy engine returns decision "reject" with rule "CLM-WINDOW-DAMAGE-7D"
    When the ticket is processed
    Then no write action is proposed
    And the draft reply explains the claim window using the cited policy

  Scenario: Missing required facts trigger a clarifying question
    When an email says "some items were damaged" without an order reference or photos
    Then the agent drafts a clarifying question asking for the order or PO number and photos
    And no claim is created
    And the ticket status becomes "awaiting_customer"
