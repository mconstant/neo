# Codex host adapter

The controller runs on a trusted Linux host with Git, GitHub CLI, Codex CLI, Python 3.10+, GNU timeout and util-linux prlimit. Obtain the approved policy bundle and checkout map from the coordination repository. The invoking operator authenticates to github.com through gh. The config, adapter executable, checkout map, Git config and state directory belong to the trusted controller. Keep them outside generated worker filesystems. Access to this CLI as the operator conveys the operator's standing grants. It is unsuitable as a shared shell for untrusted programs.

| Capability | Status and boundary |
| --- | --- |
| Neo core, product and verification manifests | Upstream validator checks all three. Upstream Copilot roles and evidence contracts provided the role mapping. |
| Codex planning and review | Verified with Codex CLI 0.172.0. manifest.json selects a fixed role contract. Each job passes bounded task text or committed diff on stdin in an empty directory. The controller consumes thread.started, item.completed and turn.completed JSONL, retaining the session ID, revision, input digest and result. Approval of a PR remains a separate operation. |
| Session hooks | The controller brackets each managed process with authorization, effective flags, event records, supervision and a terminal checkpoint. The Copilot hook manifest stays specific to its host. |
| Writing and tests | An authenticated maintainer or trusted development session receives a project-specific Git worktree. Codex planner/reviewer processes have a read-only sandbox. Edits and staging take place in the assigned writer worktree. |
| Preview verification crew | Upstream ships its separate preview. Coding→verification and verification→deployment are upstream design targets. |
| Desktop session APIs | Copilot create_session/open_pr_session are unavailable in bare Codex exec. The local controller supplies worktree creation, job IDs, evidence and bounded subprocess dispatch. |
| Product ideation and workplace integrations | Outside the pilot. Task handoff, PR preparation and release remain project-specific. |

## Run a job

Set NEO_CONFIG to a trusted directory containing features.json and one configuration per project. Set NEO_CHECKOUTS to a JSON mapping of project IDs to absolute local repository paths, and NEO_STATE to a private, owner-only directory outside the policy checkout. Match the exact HTTPS origin in the registry. Fetch the registered default branch before requesting new work. Routes use the GitHub numeric account ID obtained at execution. The local-development adapter has no publication, merge, deploy or token-minting action.

```sh
python3 adapters/codex/control.py effective PROJECT
python3 adapters/codex/control.py start PROJECT stable-request-id 'Intent and acceptance criteria'
python3 adapters/codex/control.py plan PROJECT stable-request-id
python3 adapters/codex/control.py review PROJECT stable-request-id
python3 adapters/codex/control.py quality PROJECT stable-request-id pairwise
python3 adapters/codex/control.py checkpoint PROJECT stable-request-id 'PR or evidence locator'
```

A checkpoint records the maintainer's handoff and frees a writer slot. Supply one or more `--depends PRIOR-ID` on a new job to require completed prerequisites in that project. Reuse the request ID on retry. The coordinator rejects a changed intent. Evidence for a model role is cached by input digest. Each role/input pair permits at most the configured attempts. Failed allocations retain the reservation for retry or operator inspection. Independent staged files and indexes are verified by two concurrent real Git writers in the acceptance suite.

Use `stop PROJECT FEATURE` and `resume PROJECT FEATURE`. Quote `'*'` for all projects or all features. Resume clears only the matching stop. Stopped jobs require an explicit new invocation. The local dispatcher rejects new work after the stop transaction. Active managed processes poll every 150 ms and terminate the process group at the interruptible step, leaving worktrees intact. A regression checks completion within three seconds on a responsive host. Git checkout has a serialized, bounded safe boundary as described below. A failed database lock or inaccessible host must be reported blocked. Manual editor sessions and independently hosted CI have separate lifecycles.

Run `python3 adapters/codex/check.py adapters/codex/features` with the pinned Behave dependency in adapters/quality/requirements.txt. Each required scenario and step must report passed. The local runner retains results privately. Keep backups of jobs.db using SQLite's online backup API. Restore and check integrity offline, verify worktree and branch identities, then reconcile remote writes before resuming.

[Upstream lifecycle](../../docs/concepts/process-flow.md) · [Codex non-interactive mode](https://developers.openai.com/codex/noninteractive) · [Neo MIT license](../../LICENSE)

## Dispatch and evidence recovery

Seven regressions at `7908e22` reproduced skipped checkout hooks, delayed stop acknowledgment, media dispatch after a video stop, duplicate quality workers, unlimited retries, stale review attribution and an orphaned worktree lock. The independent review and reproduction are indexed in the operator's private coordination backlog. The source scenarios live in [dispatch reliability acceptance](features/reliability.feature).

Each Git common directory has an allocation mutex. Trusted configured hooks run normally. The controller commits a reservation before checkout and holds the stop database lock only through spawn. A stop can therefore return during a slow checkout. An already-started checkout may finish at its safe boundary (15-second deadline, then a one-second kill grace), leaving a resumable reservation. The slow-checkout regression requires acknowledgment within one second on the local test host. Stop all existing managed processes before replacing an older controller that did not pass locks to its workers.

GNU timeout inherits the task lock, so a controller crash leaves the executing worker's slot reserved until the worker exits. The test terminates a synthetic controller, verifies duplicate work is denied and recovers the job after its bounded child exits. A failed partial Git checkout with inconsistent identity is left reserved for inspection. The controller counts allocation, role and quality attempts, applies per-input retry limits and retains numbered failure receipts for quality and model work.

Quality evidence is pinned to source revision, project, job, effective configuration and adapter inputs. Replaying a successful check returns its original receipt. A receipt describes the original execution; video and traces still follow their retention limit. The shipped pairwise model executes actual Chromium video cases, so it requires browser authorization and effective browser and video controls. A video stop cancels an in-flight model. The synthetic scenario checks the dispatched contract and revision binding. It cannot establish model compliance. Every review asks for counterexamples, failure and recovery analysis, and evidence gaps. Treat a blocking finding or missing evidence as an unresolved gate. A text receipt records the review request and response. It cannot approve a PR or authorize a release. Model review pins an exact commit on the registered task branch and requires a clean working tree. If the source advances during evaluation, review fails and the maintainer requests a fresh review of the new revision.

## Host and model routing

The controller owns project identity, authorization, Git isolation, retries, evidence and releases. A text worker receives the bounded plan or review input in a private temporary directory. Its only result is a text receipt. This boundary supports repositories using different languages and build systems. Each project's validation and release commands remain specific to its stack.

Versioned project policy may select an installed host and model independently for plan and review. The actor must have both the action grant and a routing grant for the named profile. With no runtime section, existing callers use the original Codex CLI with its configured default model. An unavailable model or a revoked grant fails the request. The controller never changes provider automatically. A completed plan cannot be replayed under a different profile.

```json
{
  "runtime": {
    "profiles": {
      "development": {"host": "codex", "provider": "openai", "model": null}
    },
    "roles": {"plan": "development", "review": "development"},
    "grants": {"github:85532172": ["development"]}
  }
}
```

Code-defined adapters expose a bounded command and a strict output parser. Host names, provider names and model IDs are data. A profile cannot supply executable paths, policy, extra tools or shell commands. A receipt includes its source revision, configured host/provider/model, profile, input digest and the runtime-reported model when the host provides it. A default model or moving alias can change between runs. Pin an available concrete model when repeatability requires one.

| Host | Model / provider | Verified behavior | Remaining external verification |
|---|---|---|---|
| Codex CLI | Configured default or explicit OpenAI model | Read-only planning and review; real CLI event parsing | A selected model requires access through the operator's Codex account |
| Claude Code | Opus alias or concrete Opus ID, Anthropic | [Native CLI and loopback evidence](hosts/CLAUDE.md), tool denial and direct provider contract | A credentialed Anthropic turn |
| Hermes Agent | Explicit GLM ID, Z.AI or isolated loopback | [One-turn Hermes transport and nine loopback checks](hosts/hermes_tests/README.md) | A credentialed Z.AI turn |

These adapters cover text planning and review. Shell execution, file editing, review authority, release gates and deployment remain with their respective governed operations. Upstream Copilot plugin hooks and sessions have their own host lifecycle.

### Ephemeral worker database isolation

On Codex CLI 0.172.0 a bounded planner inherited an existing operator thread-history database larger than its per-file limit, exited with signal 25 and left a failed receipt. Each planner and reviewer now uses its own temporary SQLite and log directory. The normal 16 MiB per-file limit and operator authentication still apply. The Gherkin scenario “A Codex worker has a private database for its ephemeral session” failed before the change and passed after it. A real retry of the FROG development planner returned a revision-bound text receipt. Existing operator databases require no migration. The change is a development candidate in [Neo PR 1](https://github.com/mconstant/neo/pull/1); the incident is tracked in the private coordination repository as issue 10.

### Unexpected CLI events

The old Codex result parser inspected completed items only. A synthetic stream with a started tool, an unknown event or a second turn could produce a text-role receipt. The parser now checks every event against a single ordered thread and turn, including item starts and updates. Five Gherkin regressions failed on the previous revision and pass with the new parser. New host event kinds require an explicit compatibility review. See private Home incident 11 and [Neo PR 1](https://github.com/mconstant/neo/pull/1).

## Reviewed feature selections

Home installs the feature catalog, trusted project policy, validation driver and Neo runtime outside task worktrees. An existing project keeps its configured defaults until a complete choice passes for that environment. Introduce optional behavior with the default off. Use the ordinary `status` command for the catch-up checklist or reopen it with `feature-review PROJECT`.

```sh
home-dev feature-select home local-development '{"ponytail":false}'
home-dev feature-review home
home-dev feature-retry home local-development
```

The local-development operator requires a `feature-select` grant. The trusted project policy lists selectable names under `selection.features`, behavioral checks under `selection.gates`, and the SHA-256 of the installed `pilot/validate.py` under `selection.driver_sha256`. Catalog entries can declare `conflicts` alongside `requires`. Every listed feature needs an explicit boolean when a choice is submitted. Keeping everything off counts as reviewed. Invalid combinations leave the saved choice untouched. A later choice supersedes an earlier test.

The controller tests an unrecognized selection in a private temporary directory with a pinned trusted runner and a bounded lifetime. The runner receives JSON on stdin with the registered checkout, Git revision, project, environment, effective flags, settings and required checks. The revision is the registered remote branch tip used by job dispatch. A different checked-out branch cannot change it. Policy can declare `selection.tools` with `git`, `codex` and/or `behave` to include their observed runtime versions in the receipt. It must test the immutable source bytes, use synthetic data, and return the exact fingerprint, named gate results and concrete evidence. The runner and its dependencies come from the installed trusted bundle. Temporary directories and sanitized process environments are hygiene for **trusted** validators. Runs of untrusted project executables require an external sandbox. A failed, unavailable, stopped or missing required check keeps the candidate pending. Selection receipts never waive release gates.

Independent review needs a separate authorized identity when the project requires review. An enrolled runtime reviewer may attest a passing behavior run. An authorized human reviewer can inspect the exact checks, then submit `feature-attest PROJECT ENV FINGERPRINT`. The proposer can retry a blocked request after review or prerequisite repair. Source, settings, policy, catalog and installed runner changes invalidate old evidence. Dispatch automatically rechecks stale selections when covered by standing authority and bounds automatic retries. Status shows evidence currency. Jobs retain approved preference values from their dispatch. Emergency stops and current action grants still apply. Pre-upgrade jobs without a preference snapshot use the trusted project defaults.

History lives in the owner-only controller database. A successful activation records the request and exact receipt. A failed activation retains the previous active selection. A post-activation health check can call `feature-recover PROJECT ENV "reason"` if the project explicitly declares `selection.recovery_compatibility` for its data format. The controller looks for an earlier verified configuration with the same source, policy and data contract, honors explicit off choices and records its recovery decision. The requested preferences remain saved. If no such predecessor exists, the caller sees a blocked recovery and can use the project's separately authorized recovery procedure.

Mark a selectable feature that persists user data with `"stateful": true` in the catalog. This adds the required `state-cycle:<feature>` gate in either selected mode. The trusted driver exercises a disposable store and records four entries in `evidence["state-cycle:<feature>"]`. Each entry carries `enabled`, the same `store` identifier, and the observed `baseline_sha256`. The enabled entries also carry `feature_sha256`. The controller checks that the first enable preserves the existing baseline, the disabled baseline edit survives re-enabling, and the optional data survives the disabled edit. A missing step, changed store or lost edit blocks activation. The controller tests include reopening a real SQLite database at all four boundaries.

### Review routing

The personal controller dispatches every project `review` action through
`Control.worker` in [control.py](control.py). After host selection it reads
the installed `manifest.json` for the requested role. Optional guidance is a
separate input. The default and explicitly granted review profiles share the
same contract and retain distinct receipts. This applies to project review
requests only. Matrix attestations and production approvals follow their own
paths. Installing a new runtime requires separate operator action.

The text reviewer accepts a committed diff of at most 60,000 characters
from the job base. Plan smaller jobs when changes span multiple components.
A rejected submission supplies no review evidence. Retain each component's
base, reviewed revision and disposition, then have an independent reviewer
check the integrated result and rerun the project's acceptance checks on
the proposed merge revision. Never truncate the diff to obtain a receipt.
