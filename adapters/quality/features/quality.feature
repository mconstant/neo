Feature: Reliable evidence for a synthetic development job
  Scenario: A stopped job stays stopped after a duplicate delivery
    Given the job accepts a start and then a stop
    When the start event is delivered again
    Then the displayed state remains stopped

  Scenario: A controlled fault is reproducible and filing can be retried
    Given the legacy duplicate-delivery defect is enabled on the synthetic fixture
    When the event generator replays its recorded seed twice
    Then the same confirmed minimized finding is returned both times
    And filing the finding twice creates only one private issue

  Scenario: A stopped event generator dispatches no more events
    Given a kill switch already exists
    When the event generator runs
    Then the run is stopped before any event is delivered

  Scenario: The parameter model covers every feasible pair in execution
    When the generated cases exercise the synthetic dashboard
    Then every feasible pair was generated and executed successfully

  Scenario Outline: An operator inspects job status in the configured browser suite
    Given the browser suite is <suite> with video <video>
    When I inspect the synthetic job in the browser
    Then the suite reports <result> and the recording is <recording>
    Examples:
      | suite    | video   | result   | recording      |
      | enabled  | default | passed   | verified       |
      | enabled  | off     | passed   | disabled       |
      | disabled | default | disabled | not_applicable |

  Scenario: The passive check visits only the ephemeral test service
    When the passive HTTP policy check inspects the fixture
    Then it reports the observed headers for the synthetic response

  Scenario: A secret scan setup failure blocks a required check
    Given the secret scanner executable is unavailable
    When its gate is run against the adapter
    Then the result identifies an execution error
