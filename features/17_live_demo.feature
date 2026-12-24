@deterministic
Feature: Live demo on one machine
  With recorded answers the demo follows a script. In live mode a person writes
  a mail as a buyer and real models work on it. The money per day is limited,
  and everybody sees that live mode is on and what it has cost.

  Background:
    Given the user "sam" has the role "supervisor" and an active access token
    And the user "lee" has the role "specialist" and an active access token

  Scenario: Without live mode nobody writes as a buyer and no live model is called
    Given the demo runs on recorded answers
    And "sam" is signed in to the console
    When "sam" tries to write a mail as a buyer
    Then the request gets status 404
    And no live model is called

  Scenario: A mail written as a buyer is handled like a real mail
    Given live mode is on
    And "sam" is signed in to the console
    When "sam" writes a mail about the order "FI-1007" as the buyer "Fisher LLC"
    Then a ticket of the buyer "Fisher LLC" exists
    And the agent works on the ticket

  Scenario: A call that could pass the daily limit is not made
    Given live mode is on
    And the live calls of today have cost USD 0.49
    When a mail needs a call that may cost USD 0.04
    Then the call is not made
    And the ticket is in review with the reason "budget_exceeded"
    And the console says that the money for today is used up

  Scenario: The cost of the day survives a restart
    Given live mode is on
    And the live calls of today have cost USD 0.49
    When the worker is started again
    Then a call that may cost USD 0.04 is not made
    And on the next day the same call is made

  Scenario: Everybody sees that live mode is on and what it has cost
    Given live mode is on
    And the live calls of today have cost USD 0.12
    When "lee" opens the ticket list in the console
    Then the page says that live mode is on
    And the page shows USD 0.12 of USD 0.50

  Scenario: A sender who is now a known contact can be answered
    Given a ticket from an unverified sender that "lee" has taken
    And the sender has been added as a contact of a buyer in the ERP
    When "lee" checks the sender again
    Then "lee" can send a reply to the registered address
    And the agent does not start working on the ticket

  Scenario: A sender who is still unknown stays unanswered
    Given a ticket from an unverified sender that "lee" has taken
    When "lee" checks the sender again
    Then the page says why the sender is not verified
    And "lee" cannot send a reply on the ticket

  Scenario: A trace shows the work and no text of the customer
    Given tracing is on
    When a ticket is processed
    Then its trace has the steps, the tools, the tokens and the cost
    And the trace has no text of the mail or of the reply
