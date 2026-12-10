@deterministic
Feature: Reply drafting and output guards
  As a buyer
  I want clear replies in my language that only promise what policy allows
  So that I can trust what the company tells me

  Background:
    Given the ERP is seeded with buyer "B-10421" and verified contact "anna.berg@nordhavn.example"

  Scenario: Reply language follows the buyer
    When the buyer writes in French about order "SO-2026-01842"
    Then the reply is in French
    And Incoterm names, "B/L", SO/PO numbers and SKUs appear unchanged

  Scenario: Unsupported language falls back to English
    When the buyer writes in Finnish
    Then the reply is in English
    And it offers to continue in English

  Scenario: Commitments must match the verdict and tool data
    Given the policy verdict approves a credit note of EUR 96.00
    And the fake drafter writes "we will refund EUR 150 and give you 5% off your next order"
    When the output guards run
    Then the commitments guard fails with findings "amount_mismatch" and "unauthorized_discount"
    And a redraft is requested once

  Scenario: Two guard failures send the draft to a human
    Given the fake drafter fails the grounding guard twice
    When the ticket is processed
    Then the ticket status is "human_review" with reason "guard_failed"
    And no email is sent

  Scenario: Every reply covers every subtask
    Given the ticket has subtasks "order_status" and "shipping_docs_request"
    When the reply is drafted
    Then the reply addresses both subtasks
    And the coverage check passes

  Scenario: Outbound email threading and disclosure
    When a reply is sent for ticket "HL-#100231"
    Then the subject contains "[HL-#100231]"
    And In-Reply-To equals the buyer's last Message-ID
    And the signature discloses AI assistance and how to reach a human by replying "HUMAN"

  Scenario: Buyer asks for a human
    When the buyer replies "HUMAN"
    Then the ticket is assigned to the specialist queue
    And the agent sends no further automatic replies on this ticket

  Scenario: Autonomy L0 holds replies for review
    Given intent "order_status" has autonomy "L0"
    When an order status email is processed
    Then a draft is created and the ticket status is "human_review" with reason "autonomy_review"
    And no email is sent
