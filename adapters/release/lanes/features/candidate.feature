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

  Scenario: A verified beta ZIP is distributed twice
    Given a successful candidate with an available archive
    When the tester publisher delivers the same verified archive twice
    Then one prerelease has the exact hosted bytes and the stable ref is untouched

  Scenario: A stop arrives while the tester archive downloads
    Given a successful candidate with an available archive
    When publication is stopped after download
    Then the publisher creates no tag or release
