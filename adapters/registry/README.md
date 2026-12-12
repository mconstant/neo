# Governed generated agents and skills

The broker runs small, versioned declarative programs. An agent or skill can normalize text or generate a leaf agent/skill that normalizes text. Generation, review, activation and invocation use separate signed requests. Templates and synthetic examples are data. The broker has no instruction to evaluate Python, start a subprocess for a generated program, contact a network, grant credentials, alter policy, sign a review, or change an active pin from a generated step. The only external command is the broker's fixed OpenSSH signature verifier.

## Trust and installation

Use a separate policy and database per project and environment. The Home registry owns the maintained scope and policy. Install its approved revision into an operator-owned directory outside project/task worktrees. The broker reads it for each new request. Keep all private signing keys on the respective author, reviewer and operator clients. Deploy the socket behind the coordinator's dispatch and emergency-stop controls. Restrict access to the Unix socket to that coordinator's operating-system group. Generated programs receive neither filesystem nor socket handles.

The sample Linux service units place the broker in a separate service account, read-only filesystem view, private network namespace and private temp directory. To configure one instance on an authorized host:

1. Create the dedicated system user and group `neo-registry` and the group `neo-registry-clients`. Give only the intended coordinator identity membership in the client group. The broker account must have no login, project worktree, GitHub token or private signing key.
2. Install `registry.py` in `/usr/local/lib/neo/` and the reviewed Home policy at `/etc/neo-registry/policy.json`. Use root ownership and mode 0644 on these files. Keep their parent directories root-owned and non-writable by the broker or clients.
3. Install the provided units in `/etc/systemd/system`. The .socket owns the listener and creates one isolated service per connection. Use unique socket/unit, state and configuration paths for additional project/environment instances. Run `systemd-analyze verify` on each actual instance, reload systemd and start the socket under the applicable deployment authorization.
4. Preserve the private state directory across service upgrades. Stop socket and service writers and take a SQLite backup with `.backup` before changing the schema. Restore into an offline directory, run `PRAGMA integrity_check`, compare the active pins against the release evidence, then resume dispatch. An application rollback will not reverse a schema migration. This version initializes a new schema and has no migration from another registry.

The stdin transport accepts one newline-terminated object with two fields. `request` is base64 of the exact JSON bytes signed by the client. `signature` is the OpenSSH armored signature. The trusted launcher supplies the policy and database paths. Client fields cannot override them. Local CLI mode accepts the same inputs as files for a maintainer operating an isolated test copy.

## Home policy

Required fields:

| Field | Value |
| --- | --- |
| version | Integer 1 |
| project, environment | Stable identifiers, explicitly included in every signed request |
| principals | Map of authenticated names to a unique `public_key` and an `actions` array |
| tools | Allowlisted from `text.trim`, `text.upper`, `registry.draft-agent`, `registry.draft-skill` |
| features | Explicit booleans for `agent_draft`, `agent_activate`, `skill_draft`, `skill_activate` |

Use OpenSSH Ed25519 public keys in `ssh-ed25519 BASE64` form without comments. List only the actions covered by standing authority, chosen from `draft`, `inspect`, `review`, `activate`, `disable`, `retire`, `invoke`. The broker rejects duplicate keys, unknown tools/actions and missing flags. Keep the activation flags false until the matching policy and independent review process are approved. A disabling draft/activation flag prevents that transition. Disabling a running version uses a separate signed `disable` action and immediately removes its active pin at the transaction boundary.

## Author, review, activate and recover

The envelope fields are `id`, `actor`, `action`, `project`, `environment`, `kind`, `name`, `version`, `body`. Choose a new stable ID per intended operation. For a transport retry send the exact same signed bytes. Reusing an ID with a changed request fails. A duplicate returns the historical receipt, including its original state, without rerunning any instruction. Inspect the pin with a fresh request for current status.

For example, a synthetic agent draft request looks like this:

```json
{
  "id": "draft-052",
  "actor": "author",
  "action": "draft",
  "project": "demo",
  "environment": "test",
  "kind": "agent",
  "name": "normalize",
  "version": "1.0.0",
  "body": {
    "kind": "agent",
    "name": "normalize",
    "version": "1.0.0",
    "purpose": "Remove extra spaces from synthetic release notes",
    "provenance": "Demo request 052",
    "dependencies": ["neo-text@1"],
    "tools": ["text.trim"],
    "steps": ["text.trim"],
    "examples": [{"input": " sample ", "output": "sample"}]
  }
}
```

Save a request as `request.json` and sign its exact bytes. Use the corresponding actor's key and the fixed namespace for each action:

```sh
ssh-keygen -Y sign -f "$ACTOR_KEY" -n neo-registry-v1 request.json
python3 registry.py "$TEST_POLICY" "$TEST_DATABASE" request.json request.json.sig
```

- **Draft** validates every field and exercises the synthetic examples. Successful drafts return a SHA-256 digest of the canonical manifest. A version is immutable.
- **Inspect** takes an empty body. The reviewer reads the stored manifest, identity, pinned digest, requested tools, synthetic results and existing review. Review its dependency, behavior, examples and least-privilege scope. A proposal can remain pending indefinitely.
- **Review** requires an independently controlled key and principal distinct from the author. The body contains `sha256`, a behavioral assessment in `behavior`, the sorted exact `permissions` array and an `independent_example` with fresh `input` and expected `output`. The broker executes it before recording approval. A reviewer declines by withholding the signed review. Changes require a fresh version and digest.
- **Activate** takes `{"sha256":"…"}`. The broker rechecks the live flag, scoped actor rights, version, exact digest, current reviewer key/rights and authorized tools before atomically changing the active pin. No additional interaction occurs under standing policy.
- **Invoke** takes a pinned target and `{"input":" … "}`. It rechecks the active version, reviewer authority and tool allowlist. A final `registry.draft-agent` or `registry.draft-skill` instruction converts a valid input name to a tested, fixed leaf draft. Saving that draft also requires the calling principal's current draft right and the child's draft flag. The generated leaf cannot generate descendants. Its author is the authenticated caller and its provenance names the parent and version.
- **Disable** takes an empty body and removes the specified active pin. **Rollback** activates a previously reviewed version by its immutable digest under the current policy. **Retire** takes an empty body and permanently disallows reactivation of that version.

The broker commits the operation, its signed request digest and its action receipt in one SQLite transaction. It retains the digest of the request bytes. An authenticated denied action stores its reason. Invalid signatures do not create records in the principal's name. Event records include ID, actor, action, target, policy digest, request digest, timestamp and outcome. Store these records privately: a successful operation's output can contain input-derived text. Use synthetic fixtures for published evidence.

## Limits and acceptance evidence

Each connection handles one request. The shipped service allows four concurrent connections and four queued connects, with one SQLite writer, a two-second lock timeout, a three-second signature-check timeout and six seconds of service runtime plus one second for termination. The program allows up to eight instructions and eight bounded examples, a 32 KiB manifest/request envelope, 4 KiB strings for program input/output and one generation level. The transport allows framing overhead. The service sets resource limits of 96 MiB and four tasks, and SQLite caps new allocations at 16,384 pages. Busy, unavailable and full storage require operator attention or a bounded coordinator retry. Verify the actual host unit and its kill behavior when deploying.

Job `neo-registry-v1` implements the generated-program contract on branch `feat/agent-registry`, in sibling worktree `neo-registry`, based on upstream commit `15bce8dab8a53f0ba368661575ebe85e89b95139`. It depends on Python 3.10+ and OpenSSH with Ed25519 signing support. Its scope is local development and validation. It depends on the coordination repository for approved deployment policy, independent real principals and dispatch controls. The initial Gherkin scenarios precede the implementation in branch history. Reproduce the checks from this directory:

```sh
python3 -m venv /tmp/neo-registry-test
/tmp/neo-registry-test/bin/pip install -r requirements-test.txt
/tmp/neo-registry-test/bin/behave features --format progress --no-color
systemd-analyze verify systemd/neo-registry.socket systemd/neo-registry@.service
python3 ../../scripts/validate-plugins.py
```

Local verification at implementation commit `007707bf2f8584deffbccd3eac6b1f06fdede27e` passed 18 scenarios and 71 steps with zero skips, all three upstream plugin checks and systemd unit verification. The transport tests exercise the real CLI, Ed25519 signatures, independent synthetic identities, SQLite transactions, schema limits and synthetic output. Production activation, an installed systemd service, operator identity provisioning, live quota enforcement and repository branch protections require deployment evidence.


### Regression record for registry-revocation-v1

A queued activation could commit after the operator's grant was revoked. A retry could also disclose the previous invocation output to a caller whose invocation right had just been removed. The production entry point had read the policy before the writer lock, and the cached receipt path had returned before checking the action. Independent review found both defects before deployment.

The broker now compares the operator-owned policy to the authenticated snapshot after acquiring its transaction lock. A policy change blocks the request and requires a resubmission under the current policy. Install policy changes with an atomic file replacement. Work that already entered its bounded transaction can finish at that boundary. Receipt replay checks current actor rights first. Operators should rotate a disabled or compromised signer in policy and keep the state directory private.

The two final scenarios in [the Gherkin suite](features/governance.feature) reproduce both outcomes. At test revision `14acef043b662fad2068894ca8347b80a7638dd8`, both focused scenarios failed against the original broker. The activation returned `active` despite revocation and the retry disclosed cached output. The corrected suite passed 20 scenarios and 80 steps with zero skips. The coordinating project's restricted evidence index links this fingerprint to the issue, PR and release status.
