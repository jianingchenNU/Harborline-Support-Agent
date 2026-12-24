@deterministic
Feature: People finish the work in the console
  A person sees what the buyer sent, changes a reply before it goes out, and
  answers a ticket after taking it.

  Background:
    Given the user "sam" has the role "supervisor" and an active access token
    And the user "lee" has the role "specialist" and an active access token

  Scenario: An approver sees the photo the buyer sent
    Given an approval request for a damage claim with one photo
    And "sam" is signed in to the console
    When "sam" opens the photo from the approval page
    Then he gets the image the buyer sent
    And the description beside it is labelled as made by a model

  Scenario: A held reply is changed before it is released
    Given a ticket whose reply is held with the reason "autonomy_review"
    And "lee" is signed in to the console
    When "lee" changes the text of the reply and releases it
    Then exactly one email is sent to the verified sender address
    And the email has the changed text
    And the text before the change is kept
    And the event "reply.released" names "lee"

  Scenario: An approver changes the reply with the last approval
    Given a pending supervisor approval for the credit note of a claim
    And "sam" is signed in to the console
    When "sam" approves it with a changed reply text
    Then the reply of the ticket has the changed text
    And the agent writes no other reply for that message
    And the audit trail names "sam" as the author of the change

  Scenario: A promise of an amount nobody approved is refused
    Given a ticket whose reply is held with the reason "autonomy_review"
    And "lee" is signed in to the console
    When "lee" changes the reply to "We will refund EUR 500.00." and releases it
    Then the release is refused and the answer names "EUR 500.00"
    And no email is sent

  Scenario: A supervisor confirms an amount in his own reply
    Given a ticket without a proposed action that "sam" has taken
    When "sam" sends the reply "We will credit EUR 96.00." without confirming the amount
    Then no email is sent
    When "sam" confirms the amount and sends the reply
    Then exactly one email is sent to the verified sender address
    And the audit trail names "sam" and the amount "EUR 96.00"

  Scenario: A person answers a ticket the agent declined to answer
    Given a ticket the agent declined to answer and that "lee" has taken
    When "lee" writes a reply and sends it twice
    Then exactly one email is sent to the verified sender address
    And the email does not say that an AI wrote it
    And the audit trail names "lee" as the author of the reply

  Scenario: A person closes a ticket with a reason
    Given a ticket that "lee" has taken
    When "lee" closes the ticket with a reason
    Then the ticket status is "closed"
    And the audit trail names "lee" and the reason
    And no email is sent

  Scenario: A taken ticket stays in sight when the buyer writes again
    Given a ticket that "lee" has taken
    When the buyer writes again on the ticket
    Then "lee" finds the ticket in the list "Mine", marked as having a new message
    And the agent sends no reply
