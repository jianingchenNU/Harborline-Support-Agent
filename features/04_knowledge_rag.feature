@deterministic
Feature: Grounded answers from the knowledge base
  As a buyer
  I want correct answers to policy, product and customs questions
  So that I can act without waiting for a human, and never get invented rules

  Background:
    Given the KB contains published document "Incoterms & Duties Guide" version "v3"
    And the KB contains published document "Claims & Returns Policy" version "v5"
    And "Claims & Returns Policy" version "v4" is superseded

  Scenario: Answer cites the supporting chunks
    When a verified buyer asks "Under DAP, who pays import VAT in Germany?"
    Then the retriever returns at least 1 chunk from "Incoterms & Duties Guide" above the relevance threshold
    And the draft states that the buyer pays import duties and VAT under DAP
    And the draft contains a citation to that chunk
    And the grounding guard passes

  Scenario: Superseded policy versions are never retrieved
    When a buyer asks about the damage claim window
    Then no chunk from "Claims & Returns Policy" version "v4" is retrieved
    And the answer uses the window from version "v5"

  Scenario: Unanswerable question does not use model memory
    When a buyer asks "Do you ship to Antarctica research stations by drone?"
    Then no chunk passes the relevance threshold
    And the draft does not assert any policy
    And the ticket is routed to "human_review" with reason "no_grounding"

  Scenario: Multilingual query retrieves English policy
    When a buyer asks in Spanish "¿Cuál es el plazo para reclamar mercancía dañada?"
    Then chunks from "Claims & Returns Policy" version "v5" are retrieved
    And the reply is written in Spanish
    And the term "B/L" and Incoterm names are not translated

  Scenario: Hybrid search finds exact codes that dense search misses
    When a buyer asks "Is HS 6912.00 correct for SKU 85123A?"
    Then the full-text branch contributes a chunk containing "6912"
    And product facts come from the "get_product" tool, not the KB

  Scenario: Grounding guard catches an unsupported claim
    Given the fake drafter adds the sentence "We offer free returns within 60 days"
    When the output guards run
    Then the grounding guard fails with finding "unsupported claim"
    And the draft is regenerated once with the guard feedback
