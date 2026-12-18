@session_inactivity
Feature: Inactivity warning, session renewal and automatic sign-out

  The server decides when a session has expired. These scenarios do not wait 15 minutes:
  a step moves the session's last activity back in the session store, then the browser is
  taken offline and online again, which makes the page ask the server how long is left.

  Background:
    Given Organisation "Ministry of Agriculture" of type "ministerial-department" exists with systems "System 1"
    And the user "admin@example.gov.uk" exists
    And User "admin@example.gov.uk" has the profile "GovAssure lead" assigned in "Ministry of Agriculture"
    And the application is running
    And cookies have been "accepted"
    And the user signs in with One Login as "admin@example.gov.uk"
    And my account page has loaded with the inactivity warning ready

  Scenario: No warning before 13 minutes of inactivity
    When the session has been inactive for 12 minutes and 30 seconds
    Then the inactivity warning is not shown

  Scenario: Warning with a countdown after 13 minutes of inactivity
    When the session has been inactive for 13 minutes and 20 seconds
    Then the inactivity warning is shown with a countdown of less than 2 minutes
    And the countdown matches the time the server has left
    And the Stay signed in button has keyboard focus

  Scenario: The keyboard can reach Sign out without closing the warning
    When the session has been inactive for 13 minutes and 20 seconds
    And I press Tab on the inactivity warning
    Then the Sign out button on the warning has keyboard focus
    And the inactivity warning is still shown

  Scenario: Stay signed in renews the session and closes the warning
    When the session has been inactive for 13 minutes and 20 seconds
    And I select Stay signed in on the inactivity warning
    Then the inactivity warning is not shown
    And the session has its full inactivity period again

  Scenario: Sign out on the warning signs me out
    When the session has been inactive for 13 minutes and 20 seconds
    And I select Sign out on the inactivity warning
    Then I see the manual sign-out page
    And the previous session no longer exists

  Scenario: Activity on the page renews the session
    When the session has been inactive for 10 minutes and 0 seconds
    And I click on the page
    Then the session has its full inactivity period again
    And the inactivity warning is not shown

  Scenario: Automatic sign-out when the countdown ends
    When the session has been inactive for 14 minutes and 50 seconds
    Then the inactivity warning is shown with a countdown of less than 2 minutes
    And I am signed out automatically
    And the previous session no longer exists

  Scenario: The server signs out an expired session without the warning script
    When the session has been inactive for 15 minutes and 0 seconds without the page noticing
    And I open my account page
    Then I am signed out automatically
    And the previous session no longer exists

  Scenario: Activity in one tab renews the session in every tab
    Given WebCAF is also open in a second tab
    When the session has been inactive for 13 minutes and 20 seconds
    Then the inactivity warning is shown in both tabs
    When I select Stay signed in in the second tab
    Then the inactivity warning is closed in both tabs
    And the session has its full inactivity period again

  Scenario: Every tab is signed out when the session expires
    Given WebCAF is also open in a second tab
    When the session has been inactive for 14 minutes and 50 seconds
    Then both tabs are signed out automatically
    And the previous session no longer exists

  Scenario: Signing out in one tab signs out every tab
    Given WebCAF is also open in a second tab
    When I select Sign out in the header of the second tab
    Then the first tab shows the manual sign-out page
    And the previous session no longer exists
