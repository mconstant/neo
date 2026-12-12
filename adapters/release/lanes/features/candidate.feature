Feature: Tested candidate releases
  Scenario: A beta may ship and remain on its own branch
    Given a successful candidate with an available archive
    When the beta is inspected
    Then its immutable archive is eligible for tester distribution

  Scenario Outline: Stable promotion only accepts evidence for the proposed source
    Given a successful candidate with an available archive
    When the candidate has <problem>
    Then promotion is blocked
    Examples:
      | problem                 |
      | another revision        |
      | another repository      |
      | a disabled package gate |
      | a failed test gate      |
      | an expired archive      |
      | an unverified digest    |
      | an outdated base        |
      | a main branch source    |
