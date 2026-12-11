Feature: Scoped project work
  Scenario: Two requests write different versions of the same project file
    Given a registered project with two local writer slots
    When two concurrent delivery workers start separate changes and stage their work
    Then each index contains only its own version and the base stays clean
    And redelivery returns the original worktree
  Scenario: A stopped project prevents another dispatch
    Given a registered project with two local writer slots
    When the maintainer stops the project
    Then a new change is blocked before any branch is created
  Scenario: A running worker observes the stop
    Given a registered project with two local writer slots
    When a stop arrives during a managed worker step
    Then its process group ends within three seconds and the job records a stop
  Scenario: A dependent change cannot start early
    Given a registered project with two local writer slots
    When a change depends on an incomplete job
    Then the dependent branch does not exist
  Scenario: Feature selection belongs to the named project
    Given a registered project with two local writer slots
    When the maintainer disables planning for one project
    Then the other project can still plan
