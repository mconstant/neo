Feature: Manage a release from a scoped mobile or spoken command

  Background:
    Given a personal test project with standing local release authority

  Scenario: Retried voice commands preserve the identity of the tested artifact
    Given an eligible release candidate
    When the same fully specified promotion arrives twice
    Then the responses identify one queued operation
    When a worker publishes that operation
    Then the isolated reader serves the exact tested bytes
    And its status links the verified release to the source and checks

  Scenario: A candidate cannot be inferred from speech
    When the controller hears "promote the latest"
    Then the request is rejected without creating work

  Scenario: The caller cannot supply an identity or an unapproved environment
    Given an eligible release candidate
    When a request substitutes an actor or a different target environment
    Then neither request creates work

  Scenario Outline: Every required check must have passed on these bytes
    Given a candidate with a <state> required check
    When the maintainer requests promotion
    Then the decision is blocked with a specific <state> gate
    And the isolated reader has no active release
    Examples:
      | state          |
      | failed         |
      | disabled       |
      | not_applicable |
      | missing        |

  Scenario: Worker interruption does not lose or duplicate the promotion
    Given a queued eligible promotion
    When the worker exits during the release transaction
    Then the operation can be completed once by a fresh worker

  Scenario: Cancelled work stays cancelled across delivery retries
    Given a queued eligible promotion
    When the maintainer cancels that operation
    Then worker execution and redelivery leave it cancelled

  Scenario: Changing permissions invalidates a queued operation
    Given a queued eligible promotion
    When promotion authority is revoked before execution
    Then the worker blocks the promotion

  Scenario: A release stop fences both queued and new operations
    Given a queued eligible promotion
    When the maintainer stops local releases
    Then queued and new promotions are blocked
    And the isolated reader has no active release

  Scenario: Roll back to the exact previous release without touching user data
    Given two verified releases and separate persistent user data
    When the maintainer names the current and previous release for recovery
    Then the reader serves the first artifact and user data is unchanged

  Scenario: A stop arriving during publication takes effect at the transaction boundary
    Given a queued eligible promotion
    When the stop arrives while the worker is checking the running bytes
    Then the reader sees a whole release and subsequent work is blocked within two seconds

  Scenario: A corrupt stored artifact blocks publication
    Given a queued eligible promotion
    When a storage fault changes the candidate bytes
    Then the worker reports a digest mismatch without changing the active release

  Scenario: A caller can inspect an immutable candidate before promotion
    Given an eligible release candidate
    When the maintainer inspects candidate one
    Then the candidate report identifies the bytes, revision, checks and intended environment
    And the isolated reader has no active release

  Scenario: A policy cannot bind a running instance to a different project
    Given a queued eligible promotion
    When a policy is mistakenly copied from another project
    Then the controller refuses to recover old work into that project

  Scenario: A fresh delivery key for an already active release preserves the recovery target
    Given two verified releases and separate persistent user data
    When the maintainer sends a second promotion for the active target
    Then the prior release is still available for recovery

  Scenario: An unhealthy publication fails durably and retains its previous release
    Given an active release with a queued replacement
    When the worker fails its post-switch reader verification
    Then the failure receipt is stable and the original bytes are still served
