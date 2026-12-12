Feature: Run a bounded, tool-free role in Claude Code
  Scenario: A hosted role gets the approved Anthropic model and no ambient execution authority
    Given a trusted Claude Opus profile
    When its isolated CLI process is launched with synthetic credentials
    Then it reads the prompt from stdin with no tools, MCP, plugins or user settings
    And its child environment contains only allowed runtime values and credentials

  Scenario: The current Claude event protocol proves a single clean answer
    Given one initialized Opus turn with one assistant answer and a success result
    When the transcript is checked
    Then the receipt names the actual answering model, session and output

  Scenario Outline: Incomplete, refused and redirected turns cannot pass
    Given a Claude transcript with <condition>
    When the transcript is checked
    Then the role is blocked
    Examples:
      | condition |
      | an error result |
      | a refusal |
      | a tool use |
      | a loaded MCP server |
      | a loaded plugin |
      | a fallback model |
      | missing completion |
      | extra output |
      | conflicting sessions |
