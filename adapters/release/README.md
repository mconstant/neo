# Local release controller

The release adapter publishes a versioned, read-only JSON bulletin to a single POSIX user's isolated `local-demo` environment. The reader emits the active artifact. It can be exercised offline after installing the test dependency. The demo builds two actual Git revisions, promotes each, replays requests, rolls back, and restores a backup into a fresh directory. Persistent user data lives outside the release store.

## Reproduce the synthetic release

From this directory with Python 3.10+, SQLite and Git installed, run:

```sh
python3 -m venv /tmp/neo-release-env
/tmp/neo-release-env/bin/pip install -r requirements-test.txt
/tmp/neo-release-env/bin/behave -f progress
demo_parent=$(mktemp -d)
python3 demo.py "$demo_parent/trial" > "$demo_parent/report.json"
controller_dir="$demo_parent/trial/controller"
python3 controller.py --root "$controller_dir" show blue
python3 controller.py --root "$controller_dir" inspect
python3 controller.py --root "$controller_dir" run
```

A run of the CLI and the restored backup is recorded in [the synthetic evidence](evidence/synthetic-release.json). The worktree was `neo-release`, branch `feat/release-control`, task `local-immutable-release-v1`, based on upstream Neo `15bce8dab8a53f0ba368661575ebe85e89b95139`. The initial executable specification was authored in `3f0b3d7` before the implementation. The task depends on authenticated local process execution, a bounded Git asset and a private POSIX state directory. The permission scope is a disposable local synthetic instance. The Gherkin suite also exercises worker process death, digest corruption, evidence from disabled or missing checks, scope substitutions and a concurrent stop.

## Operation contract

Bind the client to a fixed controller path on its authenticated host. A mobile Codex session on the paired host can pass a dictated command through the same CLI. Treat the transcript as data and pass it as one argument without shell evaluation. Reuse the same client delivery key after a timeout, disconnect, or duplicate callback. Retain the returned operation ID. The installed Codex 0.172.0 exposes remote-control start, stop and pair. A physical phone dictation and pairing session remain pending. [Codex Remote](https://developers.openai.com/blog/mastering-codex-remote-for-engineering)

| Intent | Command after `controller.py --root PRIVATE_DIRECTORY` |
| --- | --- |
| Prepare a named candidate | `candidate blue FULL_GIT_COMMIT` |
| Show its gates, source and digest | `show blue` |
| See pending decisions and recent failures | `inspect` |
| Queue a promotion | `request delivery-id 'promote blue in home local-demo'` |
| Execute or retry its checked transaction | `work OPERATION_ID` |
| Read its evidence | `inspect OPERATION_ID` |
| Recover to a specific predecessor | `request rollback-id 'roll back green to blue in home local-demo'`, then `work OPERATION_ID` |
| Cancel before execution | `request cancel-id 'cancel OPERATION_ID in home local-demo'` |
| Stop future releases and fence queued work | `request stop-id 'stop releases in home local-demo'` |
| Read installed bytes | `run` |

The maintained grammar requires an exact candidate, project and environment. Ambiguous input returns exit 2 without enqueueing a job. A delivery key with changed input fails. The transport can report “Blue is queued” from `queued` and “Blue is released locally” only from `released`. Report `reason` for `blocked`; `verified` identifies a completed control action. A busy store returns a blocked response after the one-second SQLite lock timeout; the client can retry once with its saved key, then escalate. Use Home's coordinator for scoped change dispatch, project status and project-wide switches.

## Authorization and trust

The controller obtains the effective UID from the kernel. It loads an owner-only directory (`0700`), policy (`0600`) and SQLite file. The source selector comes from the policy. Request text has no identity, tool, path, shell, artifact bytes, gate-result or environment override field. Use one root per project and environment. The database pins its scope. The administrator controls the root, source checkout, executable and its parent directories. Use a separate account or sandbox that cannot access the controller/state for generated agents. A trusted same-UID operator can modify files directly. UID authentication covers the local account; it cannot identify different people sharing that account.

`demo.py` provisions a new temporary test policy and Git repo only at an explicitly new location. It creates no application or production authority. Accepted policy fields and the finite action set are defined by `policy()` and `ACTIONS`. Each execution checks the current policy and the requesting actor's standing scope; the worker must additionally hold `work`. The configuration digest binds the candidate. Change a grant/check or source and stage a fresh candidate. The adapter accepts only the `local-demo` environment. Each project's hosted release workflow remains separately governed.

## Gates, availability and recovery

* Build reads the configured Git blob at the full commit, up to 64 KiB, and records its SHA-256 and check results. The local bulletin contract requires one nonempty UTF-8 JSON message. The two local gates check schema and text round-trip. An added unsupported gate is reported missing and blocks promotion. A disabled or inapplicable required gate blocks promotion too.
* Release atomically points the local instance at the tested bytes. The worker rechecks policy, expected prior state, stored evidence, digest and active reader before the transaction commits. A crashing worker leaves the old release and the queued operation intact. Another worker can recover the operation. The reader can observe only committed state.
* SQLite serializes shared release mutations. The queue holds up to 32 operations. The atomic publication boundary performs bounded local work on one 64 KiB asset and starts no child processes. The stop test waits for a concurrent publication to reach this boundary and asserts the stop takes under two seconds on the test host. A stopped environment remains latched across restarts. A wedged filesystem or suspended process can prevent timely acknowledgment; report the stop as blocked until `inspect` confirms it.
* Recover by naming the current and immediately preceding release. This switches the pointer back to the original tested digest. The synthetic asset has no data migrations. An application schema migration needs a separately tested backward-compatible reader or data recovery plan before application rollback.
* Use SQLite's online backup API and copy the policy with mode 0600. Keep the pinned Git source and user data in separately managed backups. Restore to an isolated owner-only directory, verify identity using `inspect`, compare `run` against the recorded digest, and reconcile queued deliveries before allowing traffic. `demo.py` rehearses this restore. Replaying an older snapshot into a live controller can undo later receipts and stops.

## Twelve-factor applicability

| Factor | Applicability and evidence |
| --- | --- |
| Codebase | The reusable controller is in Neo. Each build pins one project, Git revision, path and artifact identity. |
| Dependencies | Runtime uses Python stdlib, SQLite and Git. The test harness pins Behave. Use the same interpreter and test dependency versions across jobs. |
| Config | Owner-provisioned JSON governs the exact target, gates and grants. Receipts identify the configuration digest. Production secrets belong in the host credential store. |
| Backing services | This local adapter uses a dedicated SQLite database and mounted source checkout. Preserve the database, restore it and reattach the same source path. |
| Build, release, run | Candidate creation reads the build. Promotion installs the same bytes. The reader verifies the installed digest. |
| Processes | CLI and worker processes are disposable. SQLite owns the queue and release state. |
| Port binding | The local reader exposes stdout. No network listener is needed for this environment. A native application has its own platform lifecycle. |
| Concurrency | Bounded queued jobs share a serialized writer. Independent environments can run in separate roots. |
| Disposability | Killing a worker rolls back its SQLite transaction. A fresh worker resumes the durable queue. |
| Dev/prod parity | Reuse the same entry points in rehearsal. Hosted publishing, OS signing, physical hardware and deployment need their own target-specific evidence. |
| Logs | Structured command responses and persisted operation receipts identify outcomes, actors and reasons. The caller controls retention. |
| Admin processes | The same versioned CLI stages, inspects, cancels, stops and recovers. The demo includes an isolated restore drill. |

[The Twelve-Factor App](https://12factor.net/) · [Build, release, run](https://12factor.net/build-release-run)

## Recovery regressions

Independent review of `2e3a8cf` identified two defects in the synthetic local release path. The matching [regression scenarios](features/release.feature) produced one failure and one error at that revision with the new steps attached. The corrected suite passed 18 scenarios and 80 steps with zero skips.

* A second promotion for the active candidate with a fresh delivery key replaced the previous release pointer with the active release itself. This removed the named rollback target. The controller now reports the redundant request as blocked and keeps the predecessor. Retrying the original delivery key still returns the original receipt.
* A post-switch smoke failure rolled back the new bytes and the worker's transition together, leaving the operation queued. The worker now rolls back just the publication using a savepoint and persists a terminal failure receipt. Retrying returns that receipt and leaves the original bytes active. A process crash still rolls back the whole uncommitted transaction and permits recovery from the durable queue.

The private Home pilot evidence index tracks the review issue, patch and publication status. These corrections apply to the local JSON bulletin controller. Existing application data requires no migration.

## SBOM and release notes

`candidate` measures the artifact's SHA-256, generates a CycloneDX 1.6 inventory, and previews its component delta against the active release. The bulletin is a single JSON document carrying no libraries. Its host interpreter stays outside the distributed artifact. Use `show NAME` before promotion and `changelog` after publication. The first entry is the inventory baseline. Subsequent entries retain the previous and current inventories, a complete delta, the operation ID and a concise summary. Duplicate delivery, worker retries and rollback preserve the originally shipped entry.

The worker recomputes the expected inventory and comparison before changing the active release. Missing evidence, a changed component or digest, or a comparison against a stale predecessor blocks promotion. Rerun `candidate NAME ORIGINAL_COMMIT` to prepare a fresh comparison. For a database from before the SBOM gate, first restage the active build at its original pinned revision and policy, then restage the pending candidate. Historical releases keep their original receipts. The restore rehearsal checks both inventory history and running bytes.

### Source archive release candidates

Use `inventory.py preview` in PR/build checks and `inventory.py verify` as a required step immediately before promoting the same artifact. This adapter handles uncompressed regular-file Git tar archives up to 64 MiB and 10,000 files. It indexes all shipped files and measures each named software component from its exact archive member. Use a stack-specific inventory adapter for other formats and for dependencies installed outside the archive.

```sh
git archive --format=tar --output=candidate.tar "$candidate_commit"
python3 inventory.py preview --name home --current candidate.tar --revision "$candidate_commit" \
  --components candidate-components.json --previous previous.tar --previous-revision "$previous_commit" \
  --previous-components previous-components.json --out release-inventory
python3 inventory.py verify --name home --current candidate.tar --revision "$candidate_commit" \
  --components candidate-components.json --previous previous.tar --previous-revision "$previous_commit" \
  --previous-components previous-components.json --out release-inventory
```

The trusted project packager derives each release's component map independently from that release's lockfiles and build inputs. Each row supplies a unique component name, its version or pinned commit, relative archive path, expected SHA-256, and optionally a source HTTPS URL. An empty array declares a package with no bundled third-party components. Only the first release omits all three previous-release inputs. Pin the previous artifact and its source revision in release policy. A caller who can replace that policy or supply an arbitrary component map is outside this gate's trust boundary.

Publish the generated `changelog.md`, `current.cdx.json`, `delta.json` and (from the second release) `previous.cdx.json` together with the exact artifact. Verification recomputes every file and rejects partial or mismatched evidence. Dotted numeric versions support upgrade/downgrade ordering. Opaque pins and same-version rebuilds show up as changes with both hashes. First-party file details remain in each SBOM. File-only edits can therefore produce a new artifact digest and a verified “No component changes” result.

Inventory format follows the [CycloneDX 1.6 JSON reference](https://cyclonedx.org/docs/1.6/json/).
