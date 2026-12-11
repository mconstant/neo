Feature: A project controls generated agents and skills
  Background:
    Given a synthetic project with separate author, reviewer and operator signing keys

  Scenario Outline: Reviewed versions activate under standing authority
    Given an author drafts a <kind> with passing examples
    When the reviewer approves its behavior and exact permissions
    And the operator activates the reviewed version twice with the same request
    Then one activation is recorded and the pinned version transforms new input

    Examples:
      | kind  |
      | agent |
      | skill |

  Scenario: A generated author cannot approve its own proposal
    Given an author drafts an agent with passing examples
    When its author signs a positive review
    Then the broker records a denial and no version is active

  Scenario: A draft cannot invoke an unauthorized tool
    When the author proposes a program using an undeclared tool
    Then the broker records a denial and no version is active

  Scenario: Permission expansion blocks activation even with an independent review
    Given an author drafts an agent with passing examples
    And the reviewer approves its behavior and exact permissions
    When the maintainer narrows the tool policy before activation
    Then the broker records a denial and no version is active

  Scenario: A forged reviewer identity cannot approve the version
    Given an author drafts an agent with passing examples
    When the author's key signs a review naming the reviewer
    Then signature verification fails and no version is active

  Scenario: Disabling a generated agent blocks future calls
    Given a reviewed and active agent
    When the operator disables the version
    Then a new invocation is denied

  Scenario: Rollback and retirement preserve version identity
    Given a reviewed and active agent
    When the operator activates a reviewed replacement and rolls back
    Then the original program runs and the retired replacement cannot reactivate

  Scenario: Agent and skill generation have independent controls
    Given the maintainer disables agent drafting and skill activation
    When the author submits an agent and a skill
    Then only the skill reaches review and its activation is blocked

  Scenario: Failing synthetic behavior cannot reach review
    When the author proposes a program with a failing synthetic example
    Then the broker records a denial and no version is active

  Scenario: A request scoped to a different project is rejected
    When an authorized author signs a draft naming another project
    Then the broker records a denial and no version is active

  Scenario: A forged dependency cannot introduce another evaluator
    When the author proposes a program with an unrecognized dependency
    Then the broker records a denial and no version is active

  Scenario Outline: A reviewed generator can draft a child under the caller's authority
    Given a reviewed generator for a <kind> with explicit draft rights
    When the operator invokes the generator with a new child name
    Then the child is a tested draft and cannot run before independent review

    Examples:
      | kind  |
      | agent |
      | skill |

  Scenario: A generator cannot draft after its caller loses draft authority
    Given a reviewed generator for a skill with explicit draft rights
    When the maintainer removes the caller's draft permission
    Then invoking the generator creates no child

  Scenario: A generated program cannot call a disabled capability on behalf of its caller
    Given a reviewed generator for an agent with explicit draft rights
    When the maintainer disables agent drafting
    Then invoking the generator creates no child

  Scenario: A reviewer retrieves exactly what they are asked to approve
    Given an author drafts an agent with passing examples
    When a reviewer inspects the stored version
    Then the response contains its exact digest, source, permissions and synthetic results

  Scenario: The request transport cannot replace the trusted policy path
    When a client sends a signed draft to the broker transport
    Then the version is stored under the broker's configured policy
    And a client-supplied policy path is rejected

  Scenario: Revoking a grant while activation waits for a writer blocks the queued mutation
    Given an author drafts an agent with passing examples
    And the reviewer approves its behavior and exact permissions
    When activation waits for the writer and the maintainer revokes the operator's grant
    Then the stale activation fails closed and no version is active

  Scenario: A revoked principal cannot replay a receipt containing program output
    Given a reviewed and active agent
    When an operator loses invocation rights after receiving output
    Then replaying the same signed request discloses no prior output
