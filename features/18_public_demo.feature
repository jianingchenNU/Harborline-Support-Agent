@deterministic
Feature: Public demo
  A stranger opens the address and tries the recorded demo without an account.
  The demo costs nothing to run, sends no real mail and starts again every hour.

  Scenario: A visitor signs in with one click
    Given the public demo is running
    When a visitor chooses "sam" on the sign-in page
    Then the visitor is signed in as "sam" with the role "supervisor"
    And the page says that the company is fictional and the answers are recorded

  Scenario: Outside the public demo nobody signs in without a token
    Given the public demo is switched off
    When a visitor asks for a session as "sam" without a token
    Then the request gets status 404
    And the sign-in page asks for an access token

  Scenario: A visitor finishes the damage claim
    Given the public demo is running
    And a visitor is signed in as "sam"
    When the visitor approves the claim and the credit note
    And the visitor releases the reply
    Then the ticket is resolved
    And the reply is only in the test mailbox

  Scenario: A visitor cannot use what has no recorded answer
    Given the public demo is running
    And a visitor is signed in as "sam"
    When the visitor opens the damage claim
    Then "Reject", "Change the amount" and "Draft with AI" are switched off
    And the page says that they work in the local demo
    And the server refuses them as well

  Scenario: The demo starts again every hour
    Given the public demo is running
    And a visitor has written a text on a ticket
    When the hourly reset has run
    Then the text of the visitor is gone
    And the four demo mails are there again
    And sessions from before the reset are not valid any more

  Scenario: Too many requests from one address are refused
    Given the public demo is running
    When one address sends more requests than the limit allows
    Then further requests from it get status 429
    And other visitors are still served
