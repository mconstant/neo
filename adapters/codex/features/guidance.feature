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
