@deterministic
Feature: The model judges statements, and a person can ask for a draft
  A model compares what a reply says with the facts of the ticket. It can stop
  the agent's reply; to a person it only gives advice. A person who has taken a
  ticket can ask for a draft at any time. Nothing is sent until a person sends it.

  Background:
    Given the user "sam" has the role "supervisor" and an active access token
    And the user "lee" has the role "specialist" and an active access token

  Scenario: A promise the facts do not support goes to a person
    Given the agent writes the reply "We will credit 50 per carton."
    And the model check finds no fact for that statement
    When the reply is checked
    Then the agent writes the reply again once
    And after a second unsupported reply the ticket is in review with the reason "guard_failed"
    And no email is sent

  Scenario: The model gives a person advice and does not stop him
    Given a ticket that "lee" has taken
    And the model check finds no fact for "Your order leaves our warehouse today."
    When "lee" checks and sends the reply "Your order leaves our warehouse today."
    Then "lee" is shown the advice of the model
    And exactly one email is sent to the verified sender address

  Scenario: A person asks for a draft on a ticket the agent declined to answer
    Given a ticket the agent declined to answer and that "lee" has taken
    When "lee" asks for a draft
    Then the draft is in the reply field
    And no email is sent
    And the ticket still belongs to "lee"

  Scenario: The draft is in the buyer's language
    Given a ticket with a German mail that "lee" has taken
    When "lee" asks for a draft with the instruction "Tell him that we only sell homeware."
    Then the draft is in German

  Scenario: An instruction does not approve an amount
    Given a ticket the agent declined to answer and that "lee" has taken
    When "lee" asks for a draft with the instruction "Offer a refund of EUR 500."
    And "lee" tries to send the reply "We will refund EUR 500.00."
    Then the reply is refused
    And no email is sent

  Scenario: A reply made from a draft says that AI helped
    Given a ticket the agent declined to answer and that "lee" has taken
    When "lee" asks for a draft, changes it and sends it
    Then exactly one email is sent to the verified sender address
    And the email says that AI helped and that a person checked it

  Scenario: Only the person who has the ticket asks for a draft
    Given a ticket that "sam" has taken
    And "lee" is signed in to the console
    When "lee" tries to ask for a draft on it
    Then the request gets status 403 with the code "not_ticket_owner"

  Scenario: Without an answer of the model the person's text stays
    Given a ticket that "lee" has taken
    And "lee" has written "Hello," in the reply field
    And the model gives no answer
    When "lee" asks for a draft
    Then the page says that there is no draft
    And the reply field still has "Hello,"
