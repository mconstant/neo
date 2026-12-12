Feature: Require executable evidence for every changed capability

  Scenario: A new stateful capability preserves both user edits across four transitions
    Given a registered project suite and a new stateful annotation capability
    When the capability contract gate runs
    Then the receipt identifies the passed baseline, disabled, enabled and same-store roundtrip

  Scenario Outline: Uncovered catalog changes cannot produce a passing release gate
    Given a registered project suite and a new stateful annotation capability
    And the project <gap>
    When the capability contract gate runs
    Then the release gate blocks with a concrete explanation
    Examples:
      | gap                                      |
      | omits the new capability contract        |
      | changes the default without a contract   |
      | removes the feature and its contract     |
      | omits the stateful roundtrip             |
      | uses one scenario for two modes          |
      | names a nonexistent enabled scenario     |
      | skips its enabled scenario               |
      | omits stateful handling after retirement |
