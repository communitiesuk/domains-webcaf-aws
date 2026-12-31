@one_login
Feature: First-time council registration
  Background:
    Given the claimant's email domain is allowed
    And the application is running
    And cookies have been "accepted"
    When the user signs in with One Login as "claimant@cs962.example.gov.uk"

  Scenario: The claimant can go back to the introduction
    When the claimant opens registration with 1 matching council
    Then they should see page title "Register your council – Assess and manage your council’s cyber resilience – GOV.UK"
    When click button with text "Continue"
    Then the council confirmation has no answer
    When click link with text "Back"
    Then they should see page title "Register your council – Assess and manage your council’s cyber resilience – GOV.UK"

  Scenario: A missing answer can be corrected using the keyboard
    When the claimant opens registration with 1 matching council
    And click button with text "Continue"
    And click button with text "Continue"
    Then the council error summary has focus and links to the first answer
    When the claimant confirms the council using the keyboard
    Then the claimant reaches the "other-councils" registration step
    And the other councils question has no answer
    When click button with text "Continue"
    Then the claimant reaches the "other-councils" registration step
    And the other councils error summary has focus and links to the first answer
    When the claimant selects Yes using the keyboard
    Then the claimant reaches the "select-other-councils" registration step
    And User profile model with email "claimant@cs962.example.gov.uk" should not exist

  Scenario: Back from the other councils error returns to the confirmed council
    When the claimant opens registration with 1 matching council
    And click button with text "Continue"
    And select radio with value "yes"
    And click button with text "Continue"
    And click button with text "Continue"
    And click link with text "Back"
    Then the claimant reaches the "confirm" registration step
    When click button with text "Continue"
    Then the other councils question has no answer
    When select radio with value "no"
    And click button with text "Continue"
    Then the claimant reaches the "your-details" registration step
    And User profile model with email "claimant@cs962.example.gov.uk" should not exist
    When the claimant revisits the other councils question
    Then the saved other councils answer is "No"
    When click link with text "Back"
    Then the claimant reaches the "confirm" registration step
    When click button with text "Continue"
    Then the saved other councils answer is "No"

  Scenario: The suggested council is incorrect
    When the claimant opens registration with 1 matching council
    And click button with text "Continue"
    And select radio with value "no"
    And click button with text "Continue"
    Then the claimant reaches the "incorrect" registration step
    And User profile model with email "claimant@cs962.example.gov.uk" should not exist

  Scenario: Multiple councils are linked to the same domain
    When the claimant opens registration with 2 matching councils
    Then they should see page title "Register your council – Assess and manage your council’s cyber resilience – GOV.UK"
    When click button with text "Continue"
    Then the claimant reaches the "select" registration step

  Scenario: No council is linked to a permitted domain
    When the claimant opens registration with 0 matching councils
    Then the claimant reaches the "email-not-linked" registration step
