Feature: A maintainer chooses optional features and sees exactly what was tested
  Background:
    Given a registered project with two local writer slots
    And a trusted selection checker for an optional formatter and annotations

  Scenario: An explicit keep-off ends the reminder and can be revisited
    When I open the feature checklist
    Then both preferences need my review and the baseline is active
    When I choose both optional features off
    Then the checklist records both off and the exact matrix passes
    When I choose both optional features off again
    Then the original evidence is reused without a second activation

  Scenario: A conflicting selection is explained without changing saved choices
    Given I choose both optional features off
    When I request incompatible preferences
    Then the response explains two valid alternatives and preserves the active set

  Scenario: A required check fails while the prior configuration remains usable
    Given I choose both optional features off
    When the trusted checker blocks review of the enabled formatter
    Then my choice is saved, the reminder is cleared, and the baseline remains active

  Scenario: Ordinary changes apply to the next dispatched job and stops reach existing jobs
    Given I choose both optional features off
    And a job has already started
    When I enable the formatter and start another job
    Then the original job retains its configuration and the new job sees the formatter
    And a formatter emergency stop applies to the new job immediately

  Scenario: Untrusted callers and wrong environments cannot select features
    When an unprivileged identity or a production request tries to enable the formatter
    Then no review, test or activation has been recorded

  Scenario: A different source commit invalidates a previously passing matrix
    Given I choose both optional features off
    When the project commit changes and I retry the selection
    Then the new source is tested and recorded independently

  Scenario: A later choice wins even if an earlier test finishes last
    When a slow enabled request overlaps a later keep-off request
    Then the final active selection is the latest saved one

  Scenario: A passing behavior driver cannot stand in for independent review
    Given an exact selection requires independent review
    When I enable the formatter with a checker that reports every gate passed
    Then the controller records the result and blocks activation for missing independent review
    When an authorized separate reviewer approves that exact request
    Then a retry activates the tested selection without another checklist

  Scenario: A stale active matrix is automatically tested before new work starts
    Given I choose both optional features off
    When the source changes before another job dispatches
    Then dispatch automatically obtains fresh passing evidence

  Scenario: Recovery honors a user's explicit keep-off choice
    Given the current revision has verified both an all-off and an enabled formatter selection
    When a post-activation failure requests recovery
    Then the verified compatible all-off selection is restored with its original receipt
    And the requested selection stays saved without a reminder

  Scenario: An unrelated checkout branch cannot select the tested source
    Given the worktree contains a later commit outside the registered project branch
    When I enable the formatter and start a job from the registered branch
    Then the receipt and the job both name the registered branch commit

  Scenario: Emergency stop interrupts an exact selection test at a bounded boundary
    When a formatter emergency stop arrives during a slow selection test
    Then the checker is interrupted within three seconds and its choice stays pending

  Scenario: A user can see previous choices and actual activations without reopening a reminder
    Given I choose both optional features off
    When I read the feature history
    Then I see who selected the preferences, the environment, and the activated proof

  Scenario: A stateful feature must retain both edits in the same store
    Given annotations is a stateful preference
    When the checker edits one durable store through off, on, off and on
    Then the selection receipt proves both baseline and optional edits survived

  Scenario: A passing label cannot replace a stateful round trip
    Given annotations is a stateful preference
    When the driver loses an optional edit during the final enable
    Then the reported pass is rejected and no selection becomes active
