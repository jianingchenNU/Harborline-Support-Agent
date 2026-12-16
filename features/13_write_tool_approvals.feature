@deterministic
Feature: Approval paths of the order, RMA, contact and document write tools
  As a supervisor
  I want every commercial write to run only with an approval that covers exactly what I saw
  So that the agent cannot cancel, change, return or redirect anything on its own

  Background:
    Given the ERP is seeded with buyer "B-10421" (currency "EUR") and verified contact "anna.berg@nordhavn.example"
    And users "sam" (supervisor) and "fei" (finance) exist
    And the auto-execution allowlist of commerce-mcp is empty

  # ---------- cancel_order ----------

  Scenario: Cancellation without a token is refused
    Given order "SO-2026-01901" is "PENDING_DEPOSIT" at version "v3"
    When the worker calls "cancel_order" for "SO-2026-01901" with expected_version "v3" and no approval_token
    Then the MCP server returns error type "Unauthorized"
    And order "SO-2026-01901" is not cancelled
    And no idempotency ledger row exists for that call

  Scenario: Free cancellation before production with a supervisor token
    Given order "SO-2026-01901" is "PENDING_DEPOSIT" at version "v3"
    And "sam" approved "cancel_order" for "SO-2026-01901" at version "v3"
    When the worker calls "cancel_order" with that token and expected_version "v3"
    Then order "SO-2026-01901" is cancelled in the ERP
    And no fee invoice is created
    And the token is marked as used

  Scenario: Cancellation during production books the fee and does not touch the deposit
    Given order "SO-2026-01902" is "IN_PRODUCTION" at version "v5" with a paid deposit of EUR 3,000.00
    And the cancellation policy computes a fee of EUR 1,500.00
    And "sam" approved "cancel_order" for "SO-2026-01902" at version "v5"
    When the worker calls "cancel_order" with that token and expected_version "v5"
    Then order "SO-2026-01902" is cancelled in the ERP
    And one customer invoice of EUR 1,500.00 for the cancellation fee is linked to the order
    And no refund or credit note is created for the deposit

  Scenario: A token approved for an earlier order state cannot be used after the state changed
    Given order "SO-2026-01902" was "PENDING_DEPOSIT" at version "v4" when "sam" approved "cancel_order"
    And the order has since moved to "IN_PRODUCTION" at version "v5"
    When the worker calls "cancel_order" with that token and expected_version "v5"
    Then the MCP server returns error type "Unauthorized"
    And order "SO-2026-01902" is not cancelled
    And the token is not marked as used

  Scenario: Shipped orders cannot be cancelled
    Given order "SO-2026-01903" is "SHIPPED" at version "v9"
    And "sam" approved "cancel_order" for "SO-2026-01903" at version "v9"
    When the worker calls "cancel_order" with that token and expected_version "v9"
    Then the MCP server returns error type "PolicyRejected"
    And order "SO-2026-01903" is not cancelled

  # ---------- request_order_change ----------

  Scenario: Quantity change without a token is refused
    Given order "SO-2026-01904" is "IN_PRODUCTION" at version "v2"
    When the worker calls "request_order_change" for "SO-2026-01904" setting SKU "20725" to 960 pcs with no approval_token
    Then the MCP server returns error type "Unauthorized"
    And the order lines of "SO-2026-01904" are unchanged

  Scenario: Quantity change with a supervisor token keeps the approved unit price
    Given order "SO-2026-01904" is "IN_PRODUCTION" at version "v2" with SKU "20725" at 480 pcs and unit price EUR 2.57
    And "sam" approved "request_order_change" for "SO-2026-01904" at version "v2"
    When the worker calls "request_order_change" with that token, expected_version "v2", setting SKU "20725" to 960 pcs
    Then SKU "20725" on "SO-2026-01904" has quantity 960 and unit price EUR 2.57
    And the order version is no longer "v2"

  Scenario: Orders ready to ship cannot be changed
    Given order "SO-2026-01905" is "READY_TO_SHIP" at version "v7"
    And "sam" approved "request_order_change" for "SO-2026-01905" at version "v7"
    When the worker calls "request_order_change" with that token and expected_version "v7"
    Then the MCP server returns error type "PolicyRejected"
    And the order lines of "SO-2026-01905" are unchanged

  Scenario: Ship-to changes are not supported by the tool
    Given order "SO-2026-01904" is "IN_PRODUCTION" at version "v2"
    And "sam" approved "request_order_change" for "SO-2026-01904" at version "v2"
    When the worker calls "request_order_change" with that token changing the ship-to address
    Then the MCP server returns error type "ValidationError"
    And the order of "SO-2026-01904" is unchanged

  # ---------- create_rma ----------

  Scenario: RMA without a token is refused
    Given order "SO-2026-01906" is "DELIVERED" with SKU "85038" delivered 1008 pcs
    When the worker calls "create_rma" for 48 pcs of SKU "85038" with no approval_token
    Then the MCP server returns error type "Unauthorized"
    And no return is created

  Scenario: RMA with a supervisor token creates the return
    Given order "SO-2026-01906" is "DELIVERED" at version "v11" with SKU "85038" delivered 1008 pcs
    And "sam" approved "create_rma" for "SO-2026-01906" at version "v11"
    When the worker calls "create_rma" with that token for 48 pcs of SKU "85038"
    Then one return for 48 pcs of SKU "85038" exists for "SO-2026-01906"

  Scenario: Returns can never exceed what was delivered
    Given order "SO-2026-01906" is "DELIVERED" with SKU "85038" delivered 1008 pcs and 1000 pcs already returned
    And "sam" approved "create_rma" for "SO-2026-01906" at its current version
    When the worker calls "create_rma" with that token for 48 pcs of SKU "85038"
    Then the MCP server returns error type "ValidationError"
    And no new return is created

  # ---------- update_contact ----------

  Scenario: Contact update without a token is refused
    When the worker calls "update_contact" for contact "anna.berg@nordhavn.example" setting phone "+45 1234 5678" with no approval_token
    Then the MCP server returns error type "Unauthorized"
    And the contact's phone is unchanged

  Scenario: Contact update with a supervisor token changes allowed fields only
    Given "sam" approved "update_contact" for contact "anna.berg@nordhavn.example" at its current version
    When the worker calls "update_contact" with that token setting phone "+45 1234 5678"
    Then the contact's phone is "+45 1234 5678"

  Scenario: The contact email address can never be changed through the tool
    Given "sam" approved "update_contact" for contact "anna.berg@nordhavn.example" at its current version
    When the worker calls "update_contact" with that token setting email "anna@new-domain.example"
    Then the MCP server returns error type "ValidationError"
    And the contact's email is "anna.berg@nordhavn.example"

  Scenario: A contact of another buyer is not found
    Given buyer "B-20977" has contact "ops@other-buyer.example"
    When the worker acting for buyer "B-10421" calls "update_contact" for contact "ops@other-buyer.example"
    Then the MCP server returns error type "NotFound"

  # ---------- send_document (R1) ----------

  Scenario: An issued document goes to a verified contact without a token
    Given order "SO-2026-01906" has an issued "BL_COPY"
    When the worker calls "send_document" for "BL_COPY" of "SO-2026-01906" to "anna.berg@nordhavn.example" with no approval_token
    Then the document send is recorded once for that idempotency key

  Scenario: Documents are never sent to a contact that is not a verified contact of the buyer
    Given order "SO-2026-01906" has an issued "BL_COPY"
    When the worker calls "send_document" for "BL_COPY" of "SO-2026-01906" to "broker@customs-agent.example"
    Then the MCP server returns error type "NotFound"
    And no document send is recorded

  Scenario: Documents that are not issued cannot be sent
    Given order "SO-2026-01906" has no issued "COO"
    When the worker calls "send_document" for "COO" of "SO-2026-01906" to "anna.berg@nordhavn.example"
    Then the MCP server returns error type "ValidationError"
    And no document send is recorded

  # ---------- auto-execution allowlist ----------

  Scenario: An auto-approve verdict still needs a token when the action is not allowlisted
    Given order "SO-2026-01842" is "DELIVERED" on "2026-12-05"
    And the policy verdict for a EUR 96.00 credit note on "SO-2026-01842" is "auto_approve"
    When the worker calls "issue_credit_note" for EUR 96.00 with no approval_token
    Then the MCP server returns error type "Unauthorized"

  Scenario: Autonomy claimed by the caller is ignored
    Given the policy verdict for a EUR 96.00 credit note on "SO-2026-01842" is "auto_approve"
    When the worker calls "issue_credit_note" for EUR 96.00 with no approval_token and _meta autonomy "L3"
    Then the MCP server returns error type "Unauthorized"

  Scenario: An allowlisted auto-approve action runs without a token within the cap
    Given the auto-execution allowlist of commerce-mcp contains "issue_credit_note"
    And the policy verdict for a EUR 96.00 credit note on "SO-2026-01842" is "auto_approve"
    When the worker calls "issue_credit_note" for EUR 96.00 with no approval_token
    Then one credit note of EUR 96.00 is booked for "SO-2026-01842"
    And the write audit records decision "auto_approve"
