Feature: Know what shipped before promoting the exact artifact
  Background:
    Given a personal test project with standing local release authority

  Scenario: The first release publishes its baseline inventory only once
    Given a queued eligible promotion
    When the maintainer previews the first inventory
    Then the preview identifies the exact candidate without recording a release
    When a worker publishes that operation
    And the same worker is retried
    Then the first changelog entry links the published inventory and operation exactly once

  Scenario: Two distinct bulletins can ship identical sets of components
    Given two verified releases and separate persistent user data
    Then the second changelog records no component changes with both exact inventories

  Scenario Outline: The worker rechecks evidence after queueing
    Given an active release with a queued replacement
    When a storage fault <fault>
    Then promotion is blocked and the first inventory and release remain active
    Examples:
      | fault                                |
      | removes the staged inventory         |
      | changes the staged inventory subject |
      | adds an unshipped component          |
      | changes the predecessor inventory    |
      | changes the staged comparison        |

  Scenario: A historical candidate can regain inventory from its pinned original build
    Given a queued eligible promotion
    When a storage fault removes the staged inventory
    And the maintainer restages the identical Git revision
    Then that same queued release can publish its recovered inventory

  Scenario: Component changes remain visible and reference both pinned versions
    Given two artifacts assembled with added, removed, upgraded, downgraded and repinned components
    When their inventories are compared
    Then the complete delta identifies every changed component, direction and both component hashes

  Scenario: Verify a Git archive and the measured components from its pinned packaging inputs
    Given two Git release archives with a changed bundled component
    When I preview their SBOM comparison twice and verify it
    Then the release notes link to the complete measured inventories and delta
    And a changed delta, SBOM, archive or component pin blocks verification
