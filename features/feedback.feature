Feature: Feedback confirmation

  Scenario: A signed-out visitor receives confirmation when Notify is unconfigured
    Given the application is running
    And I navigate directly to "/public/feedback/"
    When enter text "I could not find the help page." for id "id_feedback"
    And click button with text "Send feedback"
    Then page has heading "Thank you for your feedback"
