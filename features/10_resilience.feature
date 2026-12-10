@deterministic
Feature: Graceful degradation and cost control
  As operations
  I want failures to route work to humans instead of producing wrong answers
  So that the service stays safe and affordable

  Scenario: Primary model outage uses the fallback provider
    Given the primary model returns HTTP 529 for every request
    And the fallback provider is healthy
    When a ticket is processed
    Then the classification is produced by the fallback provider
    And the span attribute "gen_ai.fallback_used" is true

  Scenario: All models unavailable routes to humans
    Given every model provider is unavailable
    When a ticket is processed
    Then the ticket status is "human_review" with reason "model_unavailable"
    And no reply is sent

  Scenario: Read tool timeout is retried, write tool is not blindly retried
    Given "get_shipment_tracking" times out once and then succeeds
    When an order status ticket is processed
    Then the read call is retried and succeeds
    Given "issue_credit_note" times out with an approved token
    When the worker handles the timeout
    Then it queries the operation by idempotency_key before any retry

  Scenario: Per-ticket budget is enforced
    Given the per-ticket budget is USD 0.50
    And the fake model reports usage that reaches USD 0.50 mid-run
    When the next LLM call is about to start
    Then the run stops with status "human_review" and reason "budget_exceeded"

  Scenario: Worker crash resumes from the last checkpoint
    Given a ticket run has completed node "classify"
    When the worker is killed and restarted
    Then the run resumes after "classify" without re-classifying

  Scenario: Deploy is blocked when pending approvals reference a removed node
    Given a pending approval references node "await_approval" in graph version "1.3.0"
    When a deploy of graph version "1.4.0" without node "await_approval" is checked
    Then the deploy check fails with "pending interrupts on removed node"
