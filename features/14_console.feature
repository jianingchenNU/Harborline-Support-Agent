@deterministic
Feature: Console for approvers and specialists
  People do the human steps in a browser. The console signs a person in with
  their personal access token and keeps a server-side session. Page scripts
  never hold a credential.

  Background:
    Given the user "sam" has the role "supervisor" and an active access token
    And the user "lee" has the role "specialist" and an active access token

  Scenario: An approver signs in and the session is not readable by page scripts
    When "sam" signs in to the console with his access token
    Then the response sets a session cookie that is HttpOnly, Secure and SameSite=Strict
    And the response body has his name and roles but no token and no session id
    And the access token is not stored in the browser

  Scenario: An unknown, expired or revoked token gets the same answer
    When someone signs in with an unknown token
    And someone signs in with an expired token
    And someone signs in with a revoked token
    Then each attempt gets status 401 with the same body
    And no session is created

  Scenario: A signed-out session cannot be used again
    Given "sam" is signed in to the console
    When "sam" signs out
    And the old session cookie is sent again
    Then the request gets status 401

  Scenario: Revoking the access token ends its sessions
    Given "sam" is signed in to the console
    When his access token is revoked
    Then his next console request gets status 401

  Scenario: A request from another origin cannot decide an approval
    Given "sam" is signed in to the console
    And an approval request is pending for the role "supervisor"
    When a page on another origin posts an approval decision with his session cookie
    Then the request gets status 403
    And no decision is recorded

  Scenario: A held reply is released once and sent once
    Given a ticket whose reply is held with the reason "autonomy_review"
    And "lee" is signed in to the console
    When "lee" releases the reply twice
    Then exactly one email is sent to the verified sender address
    And the event "reply.released" names "lee"
    And the ticket status is "resolved"

  Scenario: A discarded reply is never sent
    Given a ticket whose reply is held with the reason "autonomy_review"
    And "lee" is signed in to the console
    When "lee" discards the reply
    Then no email is sent for that draft
    And releasing it afterwards gets status 409
    And the ticket status is "human_review"

  Scenario: A reply held for suspected injection cannot be released
    Given a ticket whose reply is held with the reason "injection_suspected"
    And "sam" is signed in to the console
    When "sam" tries to release the reply
    Then the request gets status 409 with the code "not_releasable"
    And no email is sent

  Scenario: A ticket whose buyer asked for a human is in the specialist queue
    Given a buyer replied "HUMAN" on a ticket
    When "lee" opens the specialist queue
    Then the ticket is listed with the reason "human_requested"
    And the ticket offers no release of a reply
