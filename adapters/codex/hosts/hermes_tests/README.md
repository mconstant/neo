# Hermes tool-free planning and review

The controller selects the registered `hermes` host with a project-approved `provider` and `model`. The trusted launcher uses the pinned Hermes Agent Python runtime and its `ChatCompletionsTransport.build_kwargs`, `validate_response` and `normalize_response` methods for one text turn. The same provider data path serves OpenAI-compatible APIs in the interactive agent. This role receives the coordinator's task, contract, pinned source/base revisions and bounded patch. It has no agent tool loop, shell, file browser, persistent thread, memory store, model fallback or interactive plugin discovery. [Hermes transport at the verified revision](https://github.com/NousResearch/hermes-agent/blob/56b897886c4709c56b915c6e8b3bf90654052fca/agent/transports/chat_completions.py)

**Provisioning.** Keep a clean operator-controlled checkout at commit `56b897886c4709c56b915c6e8b3bf90654052fca` and a separate trusted environment built from that revision's `uv.lock`. Install both outside agent-writeable worktrees. Python with isolated mode loads that source tree and the installed runtime's dependencies. For a fresh build, set `HERMES_SRC` and `PY314` to the absolute pinned source directory and Python 3.14 interpreter:

```sh
trial=$(mktemp -d)
mkdir "$trial/client" "$trial/profile"
(cd "$HERMES_SRC" && env -i PATH=/usr/bin:/bin HOME="$trial/client" \
  HERMES_HOME="$trial/profile" HERMES_RUNTIME_DIR="$trial/store" \
  "$PY314" -B -m pm.build_env --source . --out "$trial/venv" \
  --python "$PY314" --no-install-project)
export TEST_HERMES_SOURCE="$HERMES_SRC" TEST_HERMES_PYTHON="$trial/venv/bin/python"
```

Set the trusted host's `NEO_HERMES_CONFIG` to an absolute path to a file owned by the worker account with mode 0600. Use a protected parent directory. This is separate from the Home project permission and host/model selection policy. A live route requires both a matching project selection and an operator-enrolled exact model. Example file:

```json
{
  "version": 1,
  "python": "/opt/neo/hermes-venv/bin/python",
  "source": "/opt/neo/hermes-agent",
  "providers": {
    "zai": {
      "base_url": "https://api.z.ai/api/paas/v4",
      "models": ["glm-5.3"],
      "credential_file": "/var/lib/neo-operator/zai.key"
    }
  }
}
```

The Z.AI credential file has the same owner-only requirements. Specify the approved general API or the global coding-plan endpoint `https://api.z.ai/api/coding/paas/v4` for the relevant account. Keep the key out of command arguments, logs and repositories. The worker ignores ambient SDK tokens and proxy configuration. A `loopback` route requires a literal `http://127.0.0.1:PORT/v1` endpoint and permits no credential-file field. Only an inert fixture token reaches it. The transport permits one POST, rejects redirects, unsolicited tools, partial completions and a reported model that differs from the selected ID. Provider-reported identity is evidence from the response. A missing key, unknown model, inaccessible provider or mismatched interpreter/source blocks the attempt. JSON patch context goes to the enrolled provider only when the project's standing data-transfer scope covers the task. [Z.AI API reference](https://docs.z.ai/api-reference/llm/chat-completion)

**Acceptance.** Use a test interpreter with Behave 1.3.3 and the two `TEST_HERMES_*` variables above. From the Neo root:

```sh
python adapters/codex/check.py adapters/codex/hosts/hermes_tests/features
```

These scenarios call the real pinned Hermes transport inside an isolated Python process, post to a disposable loopback Chat Completions server and verify the exact messages, model and absence of tools. Negative cases exercise a provider 404, a substituted model, an unsolicited tool request and invalid provisioning. Each invocation receives synthetic text only, with no external model service, project data or account credentials. Live GLM inference, actual account model availability, latency and billing require a separately authorized provider enrollment and synthetic live run. Subsequent use stays within the parent's time, file-size, cancellation and retry limits.

The `hermes-text-role` pull-request job checks out the pinned upstream source, builds its frozen Python environment, and exercises the same loopback tests on a fresh Ubuntu runner. The job requires read access to the public source and dependency registries. A provisioning failure fails this job.
