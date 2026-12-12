# Local quality adapter

This adapter exercises a synthetic job lifecycle and a one-page evidence viewer. Project native release gates still require project-owned tests against the actual candidate.

## Reproduce

From a fresh Linux development checkout with Python 3.12, change to `adapters/quality` and run the commands below. CI uses the same entry points. Browser binaries, libraries and Python packages are installation prerequisites. A missing prerequisite fails execution.

```bash
python3 -m venv /tmp/neo-quality
. /tmp/neo-quality/bin/activate
python -m pip install -r requirements.txt
python -m playwright install --with-deps --only-shell chromium
python acceptance.py
python quality.py pairwise
python quality.py browser --enable
python quality.py browser --enable --no-video
python quality.py passive
python quality.py monkey --seed 0
```

The acceptance wrapper inspects Behave's JSON report. Every scenario and step must pass. The sampler runs at most 256 in-memory events in at most five seconds and checks the stop file before each event. A caller may set `--stop-file /trusted/run/STOP` before the subcommand. The browser finishes its current bounded local journey at the case boundary. A supervising runner must enforce wall-clock termination of a stuck browser or scanner. `pairwise` is a synthetic validation suite and opts its own cases into Chromium. Configure a separate project browser gate to verify a real application.

The browser command defaults to disabled. Opting in records a WebM; `--no-video` suppresses it. Passing recordings have a SHA-256 digest and at least one decoded frame. The journey opens the fixture, expands “Inspect job”, and verifies that job 17 is verified. The trace and screenshot stay in the same run directory. `--store` selects the owner-only evidence directory. The default is `.quality-evidence/`. Each collection prunes marked journey directories older than three days. Schedule this collection or host cleanup for an idle persistent runner; treat exported copies under separate retention. Keep this directory out of public CI artifacts. Publication of aggregate counts requires no media upload. [Playwright recording lifecycle](https://playwright.dev/python/docs/videos)

## Gate contracts

| Gate | Scope | Blocking result |
| --- | --- | --- |
| `acceptance.py` | Synthetic state, private filing test double, browser/video behavior, feasible pairs, missing scanner | Failed, skipped, missing, undefined, timed out or unavailable |
| `quality.py passive` | One GET to an ephemeral, loopback-bound synthetic server, no URL input, no credentials | Response or header finding, including content-type protection, cache or framing policy; setup error reported independently |
| `scanners.py sast` | Bandit on tracked Python source in this adapter | Any medium/high result, empty scope or analyzer failure. Low findings remain visible |
| `scanners.py dependency` | pip-audit on the version-pinned adapter Python runtime and test packages | Any advisory, skipped package or failed lookup |
| `scanners.py secrets` | detect-secrets on tracked files in this adapter, offline detectors | Any candidate or scanner failure |
| `quality.py monkey` | Seeded in-process transition events including invalid input, duplicates and terminal states | Reproduced terminal-state regression, timeout, kill or execution error |
| `quality.py browser` | Per-project opt-in, synthetic viewer only | Any failed assertion, setup failure or unusable requested recording |

For scanner gates install `scanner-requirements.txt` into a dedicated virtual environment, put its executables on PATH and run each gate independently. A nonzero exit from a disabled optional gate must be interpreted as disabled by the coordinator. A required gate needs a passing execution. Finding payloads exclude raw matched secret values. A historical Git object ID in `findings.py` has one inline detect-secrets false-positive annotation. The marker documents the reviewed line; all other entropy candidates are checked. Restrict real sensitive findings to the project's private reporting route. Scanner executables and policy belong to the trusted runner. [Bandit](https://github.com/PyCQA/bandit) · [pip-audit](https://github.com/pypa/pip-audit) · [detect-secrets](https://github.com/Yelp/detect-secrets)

## Combinatorial model

`model.json` records the factor order, values, constraints, strength and generator version. Runner availability is simulated for the missing-prerequisite cases. A disabled suite never requests a browser. The test runs every row in `cases.json`, checks each observable result, enumerates the model's Cartesian product independently, removes forbidden configurations, and compares the feasible-pair set to both generated and successfully executed pairs. A stale case file, missing pair, or bad outcome fails the gate. AllPairs was selected for its Python packaging and support for filtering partial assignments. ACTS is a separate tool. This suite makes no claim of exhaustive or minimum coverage. Distinct stop, regression, off and capture scenarios complement the pair model. [AllPairs](https://github.com/thombashi/allpairspy) · [NIST combinatorial testing](https://csrc.nist.gov/projects/automated-combinatorial-testing-for-software)

Regenerate `cases.json` after intentional model changes:

```bash
python - <<'PY'
import json
from pairwise import MODEL, generate, load
MODEL.with_name("cases.json").write_text(json.dumps(generate(load()), indent=2) + "\n")
PY
python quality.py pairwise
```

## Terminal state regression

**Controlled synthetic demonstration.** A second start delivery after stop restarted a finished interaction. The pre-fix transition allowed start in any state. Commit `724ae37` reproduces the failed “A stopped job stays stopped after a duplicate delivery” scenario with actual state `running`. Commit `ad4bb6f` accepts a start only from queued and passes the same scenario. This fixture has no persistent user data or migration.

The bounded generator samples events with a private Python random generator. Seed 0 against the fault-injected version finds a failure within 69 events and replay-based reduction produces `start, stop, start`. Run `python quality.py monkey --demo --seed 0` for the nonzero finding result. The closed event vocabulary keeps reproduction evidence independent of user data.

A maintainer-operated single coordinator can call `python quality.py --store /private/coordinator file-demo --policy /trusted/filing.json --seed 0`. Provision the policy outside writable job checkouts. Expected fields are `actor`, `repository` (owner/name), numeric `repository_id`, `action` with value `file-synthetic-finding` and `environment` with value `development`. The runner needs its own GitHub identity with the specified private issue permission. Keep credentials, policy and persistent SQLite state inaccessible to generated agents. The reporter validates actor, repository ID, private visibility, permissions and route at execution. Its sole issue template accepts the catalogued demonstration, reconfirmed by replay, and emits only an integer seed and public synthetic inputs.

Use one durable store per coordination deployment and serialize issue publishers. A unique SQLite reservation precedes the GitHub POST. The cap is one new finding per UTC day per store. Replays verify the saved issue receipt. A crash between POST and receipt persistence is reconciled by an author-bound marker across open and closed issues. If an earlier reservation exists and GitHub cannot yet show its issue, the next attempt blocks. Resolve its remote state before administrative recovery. The actual issue and release tracking live in the private Home evidence index; this module only publishes the synthetic recipe.

## Verification record

Job `neo-quality-pilot-01` ran on `feat/quality-evidence` in the dedicated `neo-quality` worktree based on upstream `15bce8d`. The development grant covered local implementation, synthetic validation and one private demonstration issue. This job depends on the pinned Python packages, a local Chromium installation, and the separately authenticated private filing route. Test execution is complete on Linux. Native app and signed distribution checks are separate release gates.

At the initial pilot, all nine scenarios and 26 steps passed. Six rows covered and exercised all 27 feasible pairs. The default recording decoded successfully in Chromium 160.0.8195.19. Real private issue creation and replay both resolved to the same issue. Sanitized records of the model, scanner findings and example recording identity appear in `evidence.json`. Job state is review-ready; policy adoption, PR checks, merge and release are tracked by the coordinator.

## Catalog change acceptance

Compare the released catalog and candidate catalog in CI. Supply the registered project Behave suite from the workflow and a versioned contract file. The runner invokes Behave directly and issues a fresh receipt. Review the real scenarios and their assertions as part of independent code review.

```sh
python3 feature_contract.py --previous previous-features.json --current config/features.json \
  --contracts checks/feature-contracts.json --suite pilot/features --receipt modes.json
```

The contract JSON starts with `{"version":1,"features":{}}`. Add an entry keyed by feature ID. Set `stateful` explicitly and map `baseline`, `off` and `on` to three distinct, exact scenario names in the trusted suite. For a persistent capability, also declare `stateful: true` in the catalog and register a `roundtrip` scenario. That scenario must use the same store through off → on → off → on and assert both the baseline and optional edits survive. The baseline scenario exercises the previous release. The candidate-off scenario exercises baseline behavior with the optional dependency absent. The candidate-on scenario checks the changed behavior and retained guarantees.

Changing a default or any other catalog field triggers the same contract. Retiring a capability keeps its contract for the removal transition. Exercise both legacy settings, any required migration and the approved retirement behavior. A previously stateful catalog entry still needs its roundtrip after retirement. Keep the catalogue in sync when an implementation change affects a capability.

Undefined, skipped, failed, missing or ambiguous scenarios and missing outcome steps block the gate. A receipt identifies the catalog digests, contract digest, fresh Behave report digest, scenario locations and step counts. An unchanged catalog comparison reports `not_applicable`. Run project tests in an isolated job with the required dependency versions and permissions. The contract file can name scenarios but cannot supply shell commands or choose a different test suite.
