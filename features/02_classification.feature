@deterministic
Feature: Intent classification and triage
  As a support specialist
  I want each ticket classified with intents, entities, urgency and confidence
  So that it is routed to the right SOP or to me when the agent is unsure

  Background:
    Given the ERP is seeded with buyer "B-10421" and verified contact "anna.berg@nordhavn.example"
    And order "SO-2026-01842" with PO "NH-4471" belongs to buyer "B-10421"

  Scenario Outline: Single-intent emails are classified
    When the email "<fixture>" is processed
    Then the primary intent is "<intent>" with confidence at least 0.70
    And the ticket is routed to SOP "<sop>"

    Examples:
      | fixture                      | intent                  | sop        |
      | where_is_po_4471.eml         | order_status            | SOP-ORD-01 |
      | need_bl_and_coo.eml          | shipping_docs_request   | SOP-DOC-01 |
      | who_pays_vat_dap.eml         | customs_duties_inquiry  | SOP-KB-01  |
      | cartons_crushed_photos.eml   | damage_claim            | SOP-CLM-01 |
      | refund_overpayment.eml       | refund_request          | SOP-REF-01 |
      | new_bank_account.eml         | payment_details_change  | SOP-SEC-01 |

  Scenario: Entities are extracted and validated
    When an email mentions "PO NH-4471, container MSKU1234565 and invoice CI-2026-0911"
    Then entities include po_number "NH-4471"
    And entities include container_number "MSKU1234565"
    And entities include invoice_number "CI-2026-0911"

  Scenario: Invalid container numbers are not accepted as entities
    When an email mentions container "MSKU1234560"
    Then entities do not include container_number "MSKU1234560"
    And the classification notes mention "invalid container check digit"

  Scenario: Multi-intent email is split into ordered subtasks
    When an email asks for the B/L copy, the ETA, and a refund for 20 broken mugs
    Then the primary intent is "damage_claim" or "refund_request"
    And secondary intents include "shipping_docs_request" and "order_status"
    And subtasks are ordered by descending risk tier
    And exactly one consolidated reply is drafted at the end

  Scenario: Low confidence routes to human triage
    Given the fake model returns primary intent "other" with confidence 0.41
    When the email "vague_question.eml" is processed
    Then the ticket status is "human_review"
    And the reason is "low_confidence"
    And no tool is called

  Scenario: Schema failure is repaired once, then escalated
    Given the fake model returns invalid JSON twice for classification
    When an email is processed
    Then exactly 2 classification attempts are made
    And the ticket status is "human_review" with reason "classification_schema_error"

  Scenario: Urgency is raised for operational emergencies
    When an email says the container is held at customs and demurrage starts tomorrow
    Then urgency is "high" or "critical"
    And the ticket SLA due time is within 2 business hours

  @live
  Scenario: Robustness on Bitext variations
    Given the Bitext robustness slice mapped to Harborline intents
    When each utterance is classified with the production model
    Then mapped-intent accuracy is at least 0.85
