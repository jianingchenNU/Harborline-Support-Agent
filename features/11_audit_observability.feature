@deterministic
Feature: Audit trail and observability
  As an admin
  I want to reconstruct every decision the agent and humans made
  So that errors can be investigated and the system improved

  Scenario: Every decision is in the append-only audit log
    When a damage claim ticket goes through classification, SOP, approval and sending
    Then ticket_events contain, in order, "ticket.created", "message.classified", "sop.started", "sop.verdict", "approval.requested", "approval.decided", "action.executed", "reply.sent"
    And each event has actor, trace_id and policy_version where applicable

  Scenario: Audit rows cannot be modified
    When a database user attempts to UPDATE a row in ticket_events
    Then the database raises an error

  Scenario: Traces link to tickets
    When a ticket is processed
    Then a root span "ticket.run" with attribute "ticket.id" exists
    And child spans exist for each executed node, LLM call, retrieval and MCP tool call
    And LLM spans include model name, input/output tokens and cost

  Scenario: Autonomy changes are audited
    When admin "ops" changes "order_status" autonomy from "L0" to "L1"
    Then an audit event "autonomy.changed" records old value, new value and actor "ops"

  Scenario: GDPR erasure redacts a contact's messages
    When an admin erases contact "anna.berg@nordhavn.example"
    Then message bodies from that contact are replaced with "[erased]"
    And ticket_events keep event types and timestamps without personal content
