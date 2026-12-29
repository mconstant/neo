Feature: A maintainer can trust a retried or interrupted job
  Background:
    Given a registered project with two local writer slots

  Scenario: Allocation honors the checkout's configured hook
    When I start a change with a trusted post-checkout hook
    Then the hook records the allocated worktree

  Scenario: A stop is acknowledged during a slow Git checkout
    When a stop arrives while Git is still checking out the task
    Then the stop is recorded within one second and no later job starts

  Scenario: A pairwise model requesting video honors the project video switch
    Given a job allowed to run the synthetic quality checks
    When a pairwise request arrives after video is disabled
    Then the request is blocked before its recording worker starts

  Scenario: Redelivery reuses quality evidence
    Given a job allowed to run the synthetic quality checks
    When I deliver the same passive quality check twice
    Then one completed check and one revision-bound receipt exist

  Scenario: A repeated failed quality check exhausts its attempts
    Given a job allowed to run the synthetic quality checks
    When a misconfigured monkey check is delivered three times
    Then two bounded attempts retain their failure evidence

  Scenario: Review cannot attest to a revision committed during evaluation
    Given a job allowed to run the synthetic quality checks
    When the worktree advances during independent review
    Then the dispatched independent reviewer must try to falsify the change
    And the new revision has no successful review receipt

  Scenario: A lost controller does not admit a duplicate writer
    Given a job allowed to run the synthetic quality checks
    When a controller process is interrupted during a managed step
    Then its running child keeps the job locked until termination

  Scenario: A video stop reaches an active pairwise worker
    Given a job allowed to run the synthetic quality checks
    When a video stop arrives during the bounded pairwise process
    Then the process exits within three seconds and keeps a stopped job receipt
