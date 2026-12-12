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

Quality evidence is pinned to source revision, project, job, effective configuration and adapter inputs. Replaying a successful check returns its original receipt. A receipt describes the original execution; video and traces still follow their retention limit. The shipped pairwise model executes actual Chromium video cases, so it requires browser authorization and effective browser and video controls. A video stop cancels an in-flight model. Model review pins an exact commit on the registered task branch and requires a clean working tree. If the source advances during evaluation, review fails and the maintainer requests a fresh review of the new revision.
