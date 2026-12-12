Feature: A role can use optional project guidance under its existing permissions
  Scenario: A baseline job plans without the optional files installed
    Given a project with pinned optional planning guidance
    When planning guidance is requested with the feature disabled
    Then the worker receives its baseline input

  Scenario: A selected role receives the reviewed text
    Given a project with pinned optional planning guidance
    When planning guidance is requested with the feature enabled
    Then the worker receives the registered skill text and digest

  Scenario: An edited skill cannot enter a role session
    Given a project with pinned optional planning guidance
    When the installed skill changes after registration
    Then a role using that skill is blocked before dispatch

  Scenario: An independent matrix reviewer must receive a separate permitted text-only session
    Given an independently enrolled matrix reviewer
    When a fresh session approves an exact passing test report
    Then the attestation identifies that session and the tested selection
    When the same role session returns findings
    Then its review does not approve activation
