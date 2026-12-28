@deterministic
Feature: The agent follows a conversation and people can finish it
  A buyer often answers a question with one short line. The agent reads that line
  together with what was written before and goes on with the same request. What it
  cannot finish, a person can.

  Background:
    Given the ERP is seeded with buyer "B-10421" and verified contact "anna.berg@nordhavn.example"
    And the user "lee" has the role "specialist" and an active access token
    And the user "cora" has the role "compliance" and an active access token

  Scenario: A short answer continues the request
    Given the buyer asked when an order leaves and the agent asked which order it is
    When the buyer answers "It is SO-2026-01842."
    Then the agent answers when order "SO-2026-01842" leaves
    And the ticket does not wait for a person

  Scenario: A photo alone completes a claim
    Given the buyer reported 20 broken pieces of an order and the agent asked for a photo
    When the buyer answers "Here is the photo." with a damage photo
    Then a claim for 20 pieces of that order is proposed

  Scenario: The newest mail counts when two mails disagree
    Given the buyer reported 20 broken pieces of an order and the agent asked for a photo
    When the buyer answers "Here is the photo. It is 12 pieces, not 20." with a damage photo
    Then a claim for 12 pieces of that order is proposed

  Scenario: A later mail does not start the same claim again
    Given the agent registered a claim for 20 broken pieces and answered the buyer
    When the buyer writes "Any news about my credit note?"
    Then no new claim and no new credit note are proposed

  Scenario: The mail of a stranger does not open the conversation
    Given a ticket with an earlier mail of the buyer
    When an unverified sender writes "It is SO-2026-01842." on the ticket
    Then no model reads the earlier mails for that message
    And no email is sent

  Scenario: No system code reaches the buyer
    Given the agent writes the reply "Your order is IN_PRODUCTION and sails from CNNGB to GBFXT."
    When the reply is checked and sent
    Then the email names "Ningbo" and "Felixstowe"
    And the email contains none of "IN_PRODUCTION", "CNNGB" and "GBFXT"

  Scenario: A person may send a reply over the limit
    Given a ticket whose reply is held with the reason "reply_rate_limited"
    And "lee" is signed in to the console
    When "lee" releases the reply
    Then exactly one email is sent to the verified sender address

  Scenario: An escalated ticket is urgent, and compliance can finish it
    Given a buyer asked to change the port of discharge to a port in "Restrictedland"
    And the ticket is escalated with the priority "high" and a due time
    When "cora" takes the ticket, sends a reply and closes the ticket
    Then exactly one email is sent to the verified sender address
    And the ticket status is "closed"
