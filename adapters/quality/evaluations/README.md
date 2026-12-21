# Evaluation adapter v1

The controller replays bounded synthetic captures from a job's committed Git tree. It runs the baseline and candidate against the same case and rubric bytes. This measures whether the recorded behavior meets expectations. A project can import `evaluate(dataset, rubric, observe, guard, assess=...)` in its own isolated test harness to measure an actual component. The controller never imports Python or runs tools from a candidate.

## Portable files

Place four UTF-8 JSON files under `evaluations/SUITE/`. See the [dispatcher example](../../../evaluations/dispatcher/dataset.json) and [executable contract](runner.py). Canonical digests use SHA-256 of sorted, compact JSON with ASCII escaping. The Git revision also binds the original bytes.

| File | v1 fields |
| --- | --- |
| dataset.json | Integer version 1, dataset_version, provenance, split (`development` or `held-out`), nonempty cases |
| rubric.json | Integer version 1 and criteria mapping stable names to grading instructions |
| configuration.json | Prompt text, requested_model (use `unknown` if unavailable), parameters object for controlled settings |
| observations.json | Integer version 1 and trials object keyed by case ID. Each array has one recorded observation per repetition. A missing entry produces a missing trial. |

A case declares a stable lowercase ID, description, level (model, component, trajectory, task or development-agent), role/content messages, severity (normal or critical), method and criterion. Optional context, initial_state, tools and mock_responses describe synthetic inputs for the observer. `outputs`, `trajectories` and `final_states` each allow several exact JSON alternatives. An empty valid trajectory is written as `[[]]`. Calls specify tool and arguments. Undeclared or forbidden tools always cause critical failures. Set a case to critical for authorization-sensitive arguments and final states. Repetitions default to one.

An observation contains output (possibly null), an ordered calls array when observed, and optional final_state, plus optional metrics (latency_ms, tokens, cost_usd). A non-completed observation can supply missing, skipped, pending, blocked or unverified status and any observed calls. Metrics describe the recorded task. Never substitute fixture replay time for inference latency. A missing calls field leaves trajectory assertions unverified. Missing measurements carry zero coverage and null mean. The adapter reports every trial, pooled pass fraction and sample standard deviation of graded binary outcomes. This descriptive statistic includes differences between cases. Replay and repeated identical responses do not establish independent samples or confidence bounds.

Deterministic grading checks structured output, trajectories including arguments and final state against exact alternatives. Human, semantic and llm-judge methods additionally need a separately supplied assessor bound to the rubric. The callback returns a subjective verdict. Recorded data cannot supply its own judge. Controller replay reports these cases unverified. An actual tool executor must capture its own trace and independently inspect final state for execution evidence. Version both producer and grader before enrolling an external observer.

## Controller

Use `eval-run PROJECT JOB SUITE`, `eval-status PROJECT JOB SUITE`, or `eval-gate PROJECT JOB SUITE` through the installed controller. Discover suite names in `effective PROJECT` under `settings.evaluations`. Run requires the project's eval_run permission and effective job preference. Status and gate inspection require status permission. Gate inspection exits nonzero unless current and passed. Each result carries promotion_authority=none.

The registry maps suite names to approved dataset_digest, rubric_digest and optional thresholds (`min_score` and `max_drop`, fractions in [0,1]). Use project-calibrated values. A regression rule needs a complete paired baseline with identical dataset and rubric digests. Without thresholds any failed case fails the fixture verdict. A successful fixture verdict yields an informational optional gate or a blocked required gate. Only an independent execution verifier can supply authoritative success. Each project decides which metrics are informational. Disabled gates stay disabled, required disabled gates block, and a critical failure overrides aggregate score. Gate enrollment and downstream release decisions remain the operator's responsibility.

A suite has at most 256 trials per revision, 32 per case, four regular JSON blobs of at most 256 KiB each, and a local run deadline of at most 30 seconds plus bounded Git and cleanup operations. A run checks scoped stops between observations and before storing evidence. In the private controller state the latest receipt per project/job/suite is atomically replaced. Identical deliveries replay the receipt. Check currentness with eval-status before consumption. Archive externally only under the project's private retention policy. The job ledger retains attempt events.

The baseline is the job base. The candidate is its committed HEAD. Inspection ignores uncommitted files and reads Git objects without invoking worktree filters. Missing prior capture or configuration leaves baseline evidence missing. Changing revision, inputs, configuration, policy, applicable controls or adapter source invalidates the current receipt. A new enrollment can still run its first absolute criteria. The core has no network dependency. The authenticated controller CLI uses its ordinary GitHub identity lookup.

An explicitly regression-only max_drop policy can accept an unchanged low baseline. The eval-run exit reports absolute fixture success and approval of the contract. The eval-gate exit reports the project's configured decision. Choose min_score as well if the candidate must meet an absolute standard. Every controller receipt labels agent execution unverified. Home supplies the actual feature catalog, installed principal grants and selector acceptance tests in the [companion enrollment](https://github.com/mconstant/home/pull/18).

## Comparative experiments v1

An [experiment manifest](../../../evaluations/dispatcher-comparison/experiment.json) selects cases from the same versioned dataset and rubric contract. Each arm names the provider, requested model, effort (or null), sampling options, runtime profile, role, architecture, location, prompt, skills and simulated tool schemas. Assets and ordered skills are part of the digest. The manifest pins dataset versions, canonical digests and case-to-role assignments. An observer sees only the messages, effective role, common environment, allowed tools and their synthetic responses. The trusted v1 grader holds the expected answers.

Use `controlled` to hold inputs constant except for the declared factors. A single-factor design has exactly one varied dimension. Declare every factor in a multifactor design. Use `native` and explain unavoidable differences when each provider gets its preferred supported configuration. Record provider-specific unknowns and limits in the manifest. The manifest can vary the skill content by naming versioned assets. To test Ponytail, enroll the actual approved role skill text and version under a distinct asset. Declare runtime profile changes as an additional factor even when they accompany a model change. Control the model, effort, other prompts and rubric. A named skill with different bytes is a different input.

For each case and repetition Neo randomizes arm order with a seeded pseudorandom generator. Each observation receives a new input snapshot. The managed provider worker uses a fresh scratch directory, a stateless request and simulated tool proposals. The plan-then-answer architecture gives a second fresh request the first response as a plan. This version runs sequentially within the manifest's concurrency ceiling. There is no persistent retrieval or provider-native agent sandbox. Unsupported or incomplete observations retain their own status and coverage.

### Running and comparing

Run inside an already authorized project job with a reviewed Home experiment registration. Each command takes the project, job and suite. Supply a stable delivery ID for execution and receipt retrieval.

```sh
./home-dev bench-run neo JOB dispatcher-comparison --delivery experiment-1
./home-dev bench-history neo JOB dispatcher-comparison
./home-dev bench-report neo JOB dispatcher-comparison --delivery experiment-1 > private-report.json
python3 -I "$NEO_ROOT/adapters/quality/evaluations/benchmark_view.py" markdown private-report.json
python3 -I "$NEO_ROOT/adapters/quality/evaluations/benchmark_view.py" compare candidate.json \
  --baseline previous.json --left reference --right challenger
```

A retained receipt binds the experiment source SHA, job base SHA, delivery, adapter source digest, policy, package, arms and asset digests. Each trial retains UTC times, requested configuration via its arm, reported model ID and fingerprint if supplied, plus status, outcome and measurement coverage. The private job ledger independently records the completed receipt digest. Detailed readback requires the original operator and the benchmark-evidence grant. Immutable delivery IDs make retries idempotent. Readback marks a historical receipt stale against the current job revision, adapter or policy. A history comparison identifies the two compared revisions and rejects incompatible datasets, undeclared factors and changed grader implementations. A historical alias alone cannot establish a model release identity.

The paired effect is the difference in mean case-level pass fractions. Each case contributes one unit regardless of repeated trials. The interval is a two-sided 95% Hoeffding bound for bounded independent case means. The exact two-sided sign test excludes tied cases. Both the bound and test must support a direction before reporting one. Small hand-authored datasets cannot justify a population ranking. The report shows trial rows, descriptive variance, missing measurements, critical failures and separate quality/cost and quality/latency Pareto sets. Project-specific advisory constraints may select allowed locations, minimum distinct cases, minimum score, maximum mean milliseconds and maximum estimated USD per trial. Incomplete or critically failing arms are ineligible. A fixture shortlist measures the reporting mechanism. Consumption never updates routing.

### Provider enrollment

Live use requires all of the following in independently installed Home policy.

* Explicit project/principal `benchmark-live` and `eval_run` actions, an effective job feature, an explicit `--live` delivery and a registered package digest.
* A precise model/provider entry in the existing runtime profiles and principal grants. The experiment registration must separately authorize that profile for the exact synthetic package, adapter and supported efforts.
* Per-request token, input-byte and time limits, whole-run request/time limits, an approved conservative tariff, an estimated budget and a verified external spend cap for hosted requests. A live schedule reserves its budget once per experiment per job. Inspect interrupted deliveries before creating a new job.

The explicit adapters are `openai-chat` (OpenAI Chat Completions), `anthropic-messages` (Anthropic Messages) and `loopback-chat` (OpenAI-compatible on 127.0.0.1 at an enrolled port). Credentials come from the existing execution environment when authorized. Each adapter sends fixed text/JSON to its own origin. URL overrides, redirects, real tools and candidate code execution are outside this interface. The operator must validate supported endpoint, effort, parameters, retention and data classification before enrolling a concrete model. Example registration field values for a disposable loopback service are exercised in [the offline acceptance test](test_benchmark.py). A provider's account catalog or working CLI login supplies no benchmark grant.

Token counts and end-to-end request latency use provider usage and elapsed time where available. Missing TTFT or billing records remain unknown. Estimates use approved tariffs. Each live request checkpoints submission and reported usage in private state. Partial estimates identify known spend and missing charges. The tool_calls metric counts executed calls. The observation contains separately graded proposed calls. Simulated USD is isolated from estimates and actual charges. Subscription-plan usage is never converted to an API charge. Current nonstreaming adapters do not collect TTFT or actual invoices. Grading can measure proposed tool selection. External state requires an independent observer.

### Human and judge calibration

`home-dev bench-blind PROJECT JOB SUITE --delivery ID --left reference --right challenger` writes owner-only anonymous A/B prompts with the rubric from a retained private receipt when installed policy grants benchmark-annotate and owner-local export. The command returns the two private file paths and uses fresh system randomness for the order. Keep the owner-only crossover key separate from the judge. Obtain independent ratings offline or through a separately approved judge route. Supply a JSON array of `item`, `judge`, `pick` (A, B or tie), and optionally judge `model` and independent `human_pick`. Run `calibrate REPORT --key KEY --annotations RATINGS` for each judge's first-position selections, longer-answer selections, self-choices, swap disagreements and human agreement counts. Inspect denominators and missing ratings. These ratings never attest external state.

`trace REPORT` emits local trace metadata for a reviewed observability bridge. It excludes prompt text, answers, memory and credentials. No exchange with a Langfuse instance occurs in the adapter.
