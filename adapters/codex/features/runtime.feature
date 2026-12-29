Feature: Select a text worker without changing project authority
  Background:
    Given a registered project with two local writer slots
    And a job allowed to run the synthetic quality checks

  Scenario: A project without a host profile keeps its Codex worker
    When the legacy planner returns a completed synthetic turn
    Then its evidence identifies the default Codex host and the same project revision

  Scenario: The project asks for an unapproved model profile
    When a configured profile is selected without the actor's routing grant
    Then no worker process starts and the command is blocked

  Scenario: Switching models cannot replay evidence produced by another model
    When two explicitly approved model profiles run the same plan
    Then each profile gets its own receipt bound to its requested model

  Scenario: The selected model is unavailable
    When the configured host rejects its selected model
    Then the operation fails once without a fallback host or a successful receipt

  Scenario: A Codex worker has a private database for its ephemeral session
    When the project planner starts Codex in a disposable working directory
    Then its SQLite and log paths are bound to that temporary directory

  Scenario Outline: Text-only Codex receipts reject unexpected activity
    When a Codex stream contains <unexpected> before its final answer
    Then the text worker rejects the stream
    Examples:
      | unexpected             |
      | a started tool         |
      | an updated tool        |
      | a second turn          |
      | an unknown event       |
      | a premature completion |

  Scenario: The status reader can inspect the active routing policy
    When a project selects an approved text model for planning
    Then its effective configuration shows both roles and their actual host, provider and model

  Scenario: Selected review profiles retain the baseline role
    When the legacy reviewer and a configured model review the same task
    Then the same review contract is dispatched to both profiles with separate receipts
