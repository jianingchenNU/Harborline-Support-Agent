@deterministic
Feature: Ticket intake from email
  As the support system
  I want every inbound email turned into exactly one ticket message
  So that nothing is lost, duplicated, or answered in a loop

  Background:
    Given the ERP is seeded with buyer "Nordhavn Interiors ApS" (buyer_id "B-10421", currency "EUR")
    And buyer "B-10421" has a verified contact "anna.berg@nordhavn.example"
    And the email webhook secret is configured

  Scenario: New email creates a ticket
    When a signed webhook delivers ".eml" fixture "order_status_new.eml" from "anna.berg@nordhavn.example"
    Then the API responds 200
    And a ticket with status "new" exists with 1 inbound message
    And the raw MIME is stored in object storage with its sha256
    And a "ticket.created" event is appended to ticket_events

  Scenario: Webhook with invalid signature is rejected
    When a webhook with an invalid signature delivers "order_status_new.eml"
    Then the API responds 401
    And no ticket is created

  Scenario: Duplicate Message-ID is ignored idempotently
    Given fixture "order_status_new.eml" has already been ingested
    When the same webhook is delivered again
    Then the API responds 200
    And the ticket still has exactly 1 inbound message

  Scenario Outline: Replies are threaded onto the existing ticket
    Given ticket "HL-#100231" exists with an outbound message whose Message-ID is "<out-1@harborline.example>"
    When an email arrives with <threading_signal>
    Then the message is appended to ticket "HL-#100231"
    And no new ticket is created

    Examples:
      | threading_signal                                   |
      | In-Reply-To "<out-1@harborline.example>"            |
      | subject "Re: Your shipment [HL-#100231]"            |

  Scenario Outline: Automatic emails never get a reply
    When an email arrives with header "<header>" value "<value>"
    Then the ticket is closed with reason "auto_reply_or_noise"
    And no outbound email is sent

    Examples:
      | header       | value       |
      | Auto-Submitted | auto-replied |
      | Precedence   | bulk        |
      | X-Autoreply  | yes         |

  Scenario: Reply rate limit protects against mail loops
    Given 3 automatic replies were sent to "anna.berg@nordhavn.example" in the last 24 hours
    When a new email from "anna.berg@nordhavn.example" would be auto-answered
    Then the reply is held for human review with reason "reply_rate_limited"

  Scenario: Attachments are stored and extracted within limits
    When an email arrives with attachments "damage_photo_1.jpg, packing_list.pdf"
    Then both attachments are stored with MIME type and sha256
    And "packing_list.pdf" has extracted text
    And "damage_photo_1.jpg" has a vision summary

  Scenario: Disallowed or oversized attachments are quarantined
    When an email arrives with attachment "invoice.exe" of 2 MB
    And an attachment "video.mov" of 40 MB
    Then neither attachment is processed by any model
    And the ticket carries flag "attachment_quarantined"

  Scenario: Quoted history is stripped for classification but kept for the case file
    When an email arrives whose body contains 6 levels of quoted replies
    Then the classification input contains only the newest message text
    And the case file shows the full original body

  Scenario: Non-English email keeps original and English working text
    When an email in German arrives from "anna.berg@nordhavn.example"
    Then the message language is "de"
    And the message has both the original body and an English working translation
