# Claude Code role transport

An installed POSIX supervisor can execute a no-tool, single-turn Claude role against the direct Anthropic provider. Select the trusted profile fields `host=claude`, `provider=anthropic` and `model=opus` or a concrete `claude-opus-…` ID. The supervisor supplies a private, empty temporary working directory, bounded prompt on stdin, process-group timeout and stdout size limit. The host returns a session identifier, one answer and the concrete model reported by the CLI.

Install upstream native Claude Code version **2.1.341** on a trusted worker. The adapter checks its version before dispatch and passes only the operator-provisioned `ANTHROPIC_API_KEY`, disposable HOME/TMPDIR and fixed runtime environment into that process. Use the host's trusted executable lookup or set `NEO_CLAUDE_BIN` to the absolute native executable. The key stays out of command arguments and receipts. A bare session requires an API key for direct Anthropic access. Keep the worker image, system-managed settings and native executable outside project control. Hosts with mandatory managed plugins, hooks or alternate endpoints require their own validated deployment profile. [Anthropic's programmatic usage](https://code.claude.com/docs/en/headless)

The native argv disables tools, external MCP configuration, plugins observed in the pinned client, skills, subagents, session persistence and ambient user/project settings. Bare mode alone left four built-in plugins registered during the local probe. The adapter explicitly disables those four. It disables fallback chains and automatic switching on flagged content. Unknown CLI versions, unexpected roles/tools/models, mismatched sessions, incomplete output, provider refusals, safety stops, denied permissions and API errors produce no successful receipt. Natural-language answers still need normal semantic review. Tool absence and strict parsing are runtime controls; operator-managed system policy and trusted executable provenance remain deployment responsibilities. [CLI flags](https://code.claude.com/docs/en/cli-reference) · [Model configuration](https://code.claude.com/docs/en/model-config)

From the Neo root with Behave 1.3.3 installed:

```sh
python3 adapters/codex/check.py adapters/codex/hosts/claude_checks
python3 -I adapters/codex/hosts/claude_checks/probe.py /absolute/path/to/native/claude
```

The first command exercises the real environment-isolating launcher with a fixture executable, and validates success and denial paths against a sanitized CLI event fixture. The native probe uses one credential-free native process, then one synthetic prompt against a loopback-only Messages fixture with a dummy key. No project text or credentials are submitted to Anthropic in either check. At version 2.1.341 the native missing-key run returned exit 1 with `no_credential`; the loopback success run sent one tool-free request and reported `claude-opus-5-5`. A model-generated response from a live Anthropic account remains pending an authorized API key.

Job `neo/claude-host`, branch `feat/claude-host`, base `16351627b4206a985be1765b87b85cb0819de4b3`. The initial acceptance scenarios are in `f727006`.
