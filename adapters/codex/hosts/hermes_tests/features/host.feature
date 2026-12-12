Feature: A tool-free Hermes worker uses its authorized model route
  Background:
    Given an isolated workspace and a loopback Chat Completions fixture

  Scenario: Hermes delivers one scoped task to the selected GLM-shaped model
    When the worker plans a synthetic task with the pinned Hermes runtime
    Then the server sees only the supplied task context and no tools
    And the result contains the fixture output and provider-reported model

  Scenario: A missing provider model blocks the job
    When the model endpoint rejects the configured model
    Then no fallback provider or model is tried and the job fails

  Scenario: A provider cannot substitute another model
    When the endpoint replies under another model identity
    Then the job fails without returning a successful receipt

  Scenario: A response cannot request a tool
    When the endpoint returns an unsolicited tool request
    Then the job fails without a tool side effect

  Scenario: Live credentials cannot reach the fixture
    When the worker plans a synthetic task with the pinned Hermes runtime
    Then the loopback request carries only the fixture credential

  Scenario Outline: Operator route enrollment is required before sending anything
    Given the provisioned route has <condition>
    When the synthetic worker starts
    Then it stops before contacting the endpoint

    Examples:
      | condition                   |
      | group-readable config       |
      | unenrolled model            |
      | live route to loopback      |
      | group-readable live key     |
