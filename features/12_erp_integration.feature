Feature: ERP (Odoo 19) and logistics integration through the gateway
  As the company
  I want the agent to read and write the real ERP only through a safe gateway
  So that Odoo data stays correct even when the agent retries, races or fails

  Background:
    Given the ERP adapter is configured
    And buyer "B-10421" ("Nordhavn Interiors ApS", currency "EUR") is seeded
    And order "SO-2026-01842" with customer reference "NH-4471" belongs to buyer "B-10421"

  @deterministic @odoo
  Scenario: Buyer PO is resolved through the customer reference
    When commerce-mcp calls "get_order" with ref "NH-4471" for acting buyer "B-10421"
    Then the result has so_no "SO-2026-01842" and po_no "NH-4471"
    And the result has a non-empty version token

  @deterministic @odoo
  Scenario Outline: Order status is derived from ERP state and DCSA events
    Given the order's ERP state is "<erp_state>"
    And the latest logistics event is "<event>"
    When the order status is derived
    Then the status is "<status>"

    Examples:
      | erp_state                               | event                     | status          |
      | confirmed, deposit invoice unpaid       | none                      | PENDING_DEPOSIT |
      | deposit paid, picking waiting           | none                      | IN_PRODUCTION   |
      | picking assigned                        | none                      | READY_TO_SHIP   |
      | picking done                            | ACT TRANSPORT DEPA at POL | SHIPPED         |
      | picking done                            | ACT TRANSPORT ARRI at POD | ARRIVED         |
      | picking done                            | ACT EQUIPMENT GTOT laden at POD | DELIVERED |
      | cancelled                               | none                      | CANCELLED       |

  @deterministic
  Scenario: ETA comes from the latest estimated or actual arrival event
    Given shipment "HLBN26110457" has a PLN ARRI at POD on "2026-12-18"
    And a later EST ARRI at POD on "2026-12-21"
    When "get_shipment_tracking" is called for "SO-2026-01842"
    Then the eta is "2026-12-21"
    And the events list contains the DCSA codes "DEPA" and "ARRI" with classifiers

  @deterministic @odoo
  Scenario: Credit note is booked in the ERP as a customer refund document
    Given an approved token for "issue_credit_note" EUR 1,150.00 on "SO-2026-01842"
    When commerce-mcp executes "issue_credit_note" with the order's current version
    Then the ERP has one new credit note (out_refund) for EUR 1,150.00 linked to the order's invoice
    And the order's refunded-or-credited total increases by EUR 1,150.00

  @deterministic
  Scenario: Concurrent writes on the same order are serialized
    Given two approved credit-note actions for "SO-2026-01842" with the same expected version
    When both are executed at the same time
    Then exactly one succeeds
    And the other returns error type "Conflict" with the new version

  @deterministic
  Scenario: Version mismatch fails closed
    Given the order was changed after the agent read version "v-old"
    When "cancel_order" is called with expected_version "v-old"
    Then the gateway returns error type "Conflict"
    And nothing is written to the ERP

  @deterministic
  Scenario: Retried ERP write after a timeout does not duplicate the credit note
    Given "issue_credit_note" timed out after the ERP had created the credit note
    When the same call is retried with the same idempotency_key
    Then commerce-mcp finds the idempotency record and returns the existing credit note
    And the ERP has exactly one credit note for that action

  @deterministic
  Scenario: ERP unavailable routes to humans and never half-writes
    Given the ERP does not respond within 10 seconds
    When an order status ticket is processed
    Then the tool result is error type "Unavailable"
    And the ticket status is "human_review" with reason "erp_unavailable"

  @deterministic
  Scenario: Money conversion is exact for every seeded currency
    Then for each seeded currency, converting ERP amounts to minor units and back returns the same value

  @odoo
  Scenario: The integration user has least privilege
    When the Odoo integration user tries to modify a company bank account record
    Then Odoo returns an access error
    And commerce-mcp exposes no tool that could attempt it

  @odoo
  Scenario: Only the JSON-2 API is used
    When the contract suite runs against Odoo
    Then no request is sent to "/xmlrpc", "/xmlrpc/2" or "/jsonrpc"
