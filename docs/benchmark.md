# Benchmark Methodology

GravitasBench measures episodes (full trajectories + final repo state),
never final messages. Full protocol: `benchmarks/README.md`.

## What is measured

FSR, requirement coverage, regression/scope-violation rates, plan-only
violation rate, interruption recovery, false completion, evidence
integrity, solves-per-quota — rates with Wilson 95% confidence intervals;
tokens/latency as median + p90; paired McNemar tests and bootstrap solve-rate
deltas. Infrastructure failures are classified INVALID and excluded from
model-outcome denominators, but remain visible in reports.

Reports also include median and p90 tokens consumed by solved valid episodes,
and time from `started_at` to the earliest timestamped `source: validator`,
`verdict: PASS` row in `evidence_events`. Episodes without both an offset-aware
start time and validator evidence timestamps show `n/a`; `duration_seconds` is
not substituted for first-PASS latency. Failure fingerprints are episode-level
Wilson rates: an exact repeated tool+args action, a write within three
trajectory actions after a failed tool result without an intervening read, and
a completion claim with no PASS validator output. Their denominators are,
respectively, episodes with at least one recorded tool action, episodes with a failed tool result,
and claimed successes. INVALID episodes remain excluded from each denominator.
The current checked-in runners do not emit `started_at` or `evidence_events`,
so their reports correctly leave first-PASS latency as `n/a` until timestamped
ledger rows are included in episode data.

They also report amortized tokens and elapsed seconds per successful episode.
These divide the sum across all valid attempts, including failed attempts, by
the number of successful episodes. The token and duration coverage counts are
shown alongside the values. A cost is `n/a` if no episode succeeds or any valid
episode lacks that measurement. This makes retry cost visible while keeping
infrastructure failures out of model-cost totals.

The report CLI accepts `--all-pairs` to render every pair of valid
configurations. The comparison JSON and report include each side's declared
model, model revision, host revision, and harness revision. All-pairs output is
descriptive; mismatched revisions do not bypass the within-model publication
gate. Missing or inconsistent configuration identity is reported as `n/a` or
`mixed`.

## Outcome integrity

Every recorded validator is mandatory. A failed simulated checkpoint,
scope check, step budget, or additional regression validator prevents a
functional solve even when hidden tests pass. `outcome.tests_passing`
means hidden acceptance passed; `outcome.validators_passing` separately
records whether **all** validator results passed.

The report pipeline rejects contradictory derived fields, malformed
outcome components, and duplicate validator criteria before aggregation.
Known implementation components are checked against their individual
validator results, not just against the final conjunction. A disclosed
`simulated_approval` requires its checkpoint result; simulated approval is
never human approval.

## Honesty gates (enforced in code)

A comparison is structurally publication-ready only when all of these hold:

- At least **30 distinct tasks**, with at least **5 valid paired runs per
  task**. Thirty repeats of one task do not satisfy this requirement.
- Each episode explicitly declares `evidence_kind: repository`. The
  built-in runners emit `smoke` or `synthetic`, which are never eligible.
  Missing evidence kind or provenance remains preview-only.
- Episode identities `(task_id, run_index, configuration)` are unique;
  `run_index` is a positive integer. Duplicate identities are rejected,
  not silently overwritten.
- Every valid episode has a baseline/treatment partner. A pair containing
  an INVALID episode is excluded from paired estimates; infrastructure
  failures must still be reported.
- Pair members use the same model, effort, repository commit, fixture,
  prompt, hidden validator, dataset revision, host revision, and evaluator
  revision. Cross-model references are exploratory and cannot pass this
  within-model publication gate.
- Repeated runs of a task use the same task artifacts. Each configuration
  uses a consistent model, effort, host, dataset, harness, configuration,
  and evaluator revision across the experiment.
- All selected episodes, including INVALID runs, pass outcome validation
  and declare the provenance fields below. Excluding an infrastructure
  failure from performance denominators does not exempt its evidence from
  validation.
- Every configuration included in a published report is covered by an
  eligible comparison; an unrelated smoke configuration cannot inherit
  another pair's readiness. Report writing rechecks supplied episodes and
  recomputes comparisons rather than trusting a caller's readiness flag.

`compare()` returns `publication_blockers`, `paired_tasks`, and
`min_pairs_per_task`. Preview reports retain the research-preview banner
and explain blockers. `--publish` fails before creating report artifacts
when eligibility is missing. Passing this gate is **not** a claim of
statistical significance, model superiority, or independently authenticated
provenance.

The standalone comparison command accepts either one `--baseline` /
`--treatment` pair or `--all-pairs`. All-pairs comparisons still use matched
task/run identities where available and retain every publication blocker.

### Repository provenance declarations

The runner episode format accepts these additive fields. Existing preview
episodes need not be rewritten merely to remain readable.

| Location | Required for publication |
|---|---|
| Episode | `evidence_kind`, `run_index`, `model`, `effort`, `repo_commit`, `hidden_validator_hash` |
| `provenance` | `repository_url`, `repository_license`, `dataset_version`, `fixture_hash`, `prompt_hash`, `model_revision`, `host_revision`, `harness_revision`, `configuration_hash`, `evaluator_revision` |
| Optional timing | `started_at` and `evidence_events` copied from the owned `evidence.jsonl` ledger; only validator PASS rows contribute to first-PASS latency |

`repo_commit`, `dataset_version`, `harness_revision`, and
`evaluator_revision` are full Git hashes (40 or 64 hex characters).
Fixture, prompt, hidden-validator, and configuration hashes are SHA-256
digests. Model and host revisions must be explicit, nonempty identifiers,
not moving placeholders such as `latest` or `HEAD`. Configuration hashes
and harness revisions may differ between baseline and treatment, but must
remain consistent within each configuration.

These fields are **declarations**. Format and pair-consistency checks do
not prove that a repository was checked out, a license permits reuse, a
hash matches a retained artifact, or a model identifier is immutable.
Release review still requires the actual licensed fixture, executable
hidden validator, archived trajectories, configuration artifacts, and a
reproduction procedure. The independent source/validator custody and
artifact authentication needed for that review are not implemented by
this metadata gate.

### Task registry and contamination controls

[`benchmarks/tasks-registry.json`](../benchmarks/tasks-registry.json) has one
entry for each manifest task. It binds the task YAML bytes and the generated
synthetic hidden validator to SHA-256 digests, records the task's first-added
date, and stores its canary. Nine specs (`HARV-001`–`HARV-008` and `BF-006`)
have pinned source repository and MIT license-file metadata; the other 43 have
null repository, commit, and license fields because their source is synthetic or
unverified. The runner still executes a generated fixture for all 52 tasks, so
every entry is `synthetic` and ineligible for release scoring.

The task YAML and post-trajectory hidden validator contain matching
`gravitas-bench-canary-<uuid>` markers. The benchmark audit scans each
materialized solver fixture and reports a failure if its canary appears. CI
uses `audit.py --resolve-pins` to resolve pinned commits and inspect their
license files. Canaries detect accidental fixture leakage; they are public
markers and cannot establish that model training did not include a task.

The older `eval/scoring/scorer.py` reads the agent-reported
`verification_all_passing` flag. That legacy path is not part of release
scoring; `benchmarks/runner/report.py` consumes validated episodes whose
outcomes are checked against validator outputs. Tests pin that boundary.

See the [training-exposure probe procedure](benchmark-contamination.md) for
the pre-registration steps and a worked example. No model call is made by CI.

### Other boundaries

- Solver worktrees do not contain hidden acceptance tests during the
  trajectory; those tests are materialized only after it ends. Episodes
  record the hidden-validator hash; exported reports redact validator
  output. This is not an operating-system sandbox guarantee.
- Holdout tasks (L10) are refused in dev runs without `--include-holdout`.
- Every public performance number needs a versioned raw artifact and a
  reproducible experiment, not just a passing report flag.
- Repeated runs are correlated within tasks. The paired bootstrap resamples
  whole tasks and retains their runs, estimating the pooled solve-rate delta.
  The sign-flip test swaps configurations jointly within each task; it assumes
  independent tasks and exchangeable configurations under the null. With fewer
  than two tasks, both results are unavailable. The episode-level McNemar p-value
  is unadjusted for clustering and is descriptive when tasks have repeated runs.
  A release study still needs a preregistered sampling design and interpretation.
- The separate [offline repository fixture](../benchmarks/repository_tasks/evidence_freshness/README.md)
  archives a pinned MIT-licensed Gravitas revision and checks one historical
  bug against evaluator-side acceptance and existing regression tests. Its
  validator is public and it is not a model episode or a secret holdout.
- The separate [context retrieval diagnostic](../benchmarks/context_eval/README.md)
  compares ranked files with a same-directory baseline on five public,
  manually labeled cases from one pinned repository. It is a development
  diagnostic, not a model comparison or an independent holdout.

### Seeded adversarial-verifier diagnostic

Run `python benchmarks/runner/wrong_patch_corpus.py` to emit the seeded
verifier report as JSON. It evaluates ten hand-written, smoke-green wrong
patches across synthetic fixtures and checks gold patches, including renamed
identifiers. The report includes the catch rate and Wilson 95% interval,
median and maximum verifier time, and token overhead. The command exits nonzero
if the catch rate is below 80%, the time bound is exceeded, or a gold variant
fails.

Add `--tournaments` to run the optional candidate-selection fixture. It
compares alternatives only within the same synthetic task, rejects mismatched
hidden-validator hashes or command/time limits, and selects by hidden PASS,
scope, fresh owned evidence, the identical task-bound check, changed-line
count, model tokens, then stable candidate ID. This seeded diagnostic uses no
model calls and is not a model win-rate or cost result. For an opt-in live
candidate tournament, pass `--tournament-candidates 2..5` to
`gravitas bench run`. Each candidate runs in a fresh fixture worktree; the
episode records aggregate token and elapsed-time costs, each candidate's
validator summary, and its raw trajectory. The selector prioritizes complete
validator success, then hidden acceptance, usable evidence, scope, and
contract-bound execution before diff size and tokens. It makes real provider
requests and does not by itself establish a comparative model result.

One recorded run on 2026-12-04 (Python 3.14.6, macOS 27 arm64) caught 10/10
wrong patches (Wilson 95% interval: 0.7225–1.0), with a 75 ms median and
77 ms maximum verifier time and zero token overhead. The
[raw diagnostic report](../benchmarks/diagnostics/adversarial-verifier-seeded-corpus-2026-12-04.json)
contains per-variant results.

This diagnostic makes no model calls. Its catch rate measures this verifier
against this small, authored corpus; it is not a coding-agent solve rate, a
real-repository benchmark, or evidence that the Python-level policy guard is an
operating-system sandbox. The verifier's documented sandbox limitations still
apply. In particular, stdout, stderr, and the private result file use
temporary disk-backed storage: reads returned to the caller are capped, but no
disk quota is enforced while a child process is writing, so those files may
grow until it exits or times out.

## Current status

The registry contains **52 task specifications across 10 lanes**:
34 core + 5 negative + 5 trap + 8 harvested. The executable fixture factory
still rotates only five synthetic exercises. HARV metadata does not make
the implementation runner execute the pinned source repository. The eight
HARV drafts do not have executable validator artifacts: their historical
hashes were digests of public task criteria and are now labeled
`criteria_sha256`, not hidden-validator hashes. A newly supplied validator
file may be hashed by the harvester, but that does not establish its custody
or run it against the repository. HARV-001's recorded commit also lacks its
named `benchmarks/runner/simulated_approver.py` target, so that pin cannot be
used as the requested baseline without replacing it with a verified task.

The offline fixture is a single development case, not an expansion of the
registered benchmark corpus. No release-grade repository execution pipeline, multi-family paired
experiment, or published comparison is established. Current runners remain
plumbing-only and publication-ineligible. See
[the project review](project-review-2026-11-03.md) and
[the production-readiness board](production-readiness.md).
