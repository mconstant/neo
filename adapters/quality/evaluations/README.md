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
