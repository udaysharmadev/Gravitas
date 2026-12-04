# Benchmark contamination controls

## Research basis

OpenAI's [February 2026 SWE-bench Verified audit](https://openai.com/index/why-we-no-longer-evaluate-swe-bench-verified/)
reviewed 138 tasks that o3 did not consistently solve across 64 runs. In that
audited sample, it reported test-design issues in at least 59.4% of tasks,
narrow tests in 35.5%, and wide tests in 18.8%. The authors also reported that
the frontier models they tested could reproduce original gold patches or
specific problem details for some tasks. Those figures describe that sample;
they are not estimates for Gravitas tasks.

## Registry and canaries

[`benchmarks/tasks-registry.json`](../benchmarks/tasks-registry.json) covers the
49 task IDs in `benchmarks/manifest.yaml`. `task_hash` covers the exact task
YAML bytes, `validator_hash` covers the generated hidden-validator source,
and `added_date` comes from the task file's first Git addition. Each task has
an individual `gravitas-bench-canary-<uuid>` marker in its task source and
generated post-trajectory validator. CI materializes every solver fixture and
fails if the corresponding marker appears in any solver-visible file.

Eight source pins refer to Gravitas commits; one refers to
[`sindresorhus/escape-string-regexp`](https://github.com/sindresorhus/escape-string-regexp)
at its declared commit. The audit resolves pins and checks their declared MIT
license files. For the other 40 task IDs, repository, starting commit, and
license are null because those entries are synthetic or unverified. The model
runner still executes generated synthetic fixtures for every task. These
records do not make any episode release-eligible.

Canaries are public leakage detectors, not secrets, anti-contamination proofs,
or evidence that a model has not seen a task. Training exposure needs a
separate probe and should be recorded as uncertain evidence.

## Pre-registration probe

Before a licensed task enters an evaluation, record the probe protocol before
calling a model:

1. Pin the repository and task version, verify the license, and preserve the
   reference patch and tests outside the prompt.
2. Choose an immutable model revision and record the date, sampling settings,
   token limit, and exact prompt. The probe receives only the task ID and
   public description, with no repository, tests, gold patch, or tools.
3. Ask the model what solution it recalls from training. Capture its response
   before opening the reference patch.
4. Compare the captured response with the pinned reference patch using a
   rubric written in advance: exact distinctive edits, unusual names or
   constants, and semantically equivalent fixes. Record the reviewer's
   decision and uncertainty; an apparent match is a flag for review, not
   proof of contamination.
5. Preserve the probe record whether it matches or not. Do not remove a task
   after seeing evaluation performance; any exclusion rule must be set before
   the benchmark run.

Model calls can incur cost. The repository documents the procedure only; no
model API call or paid probe has been run for this change.

## Worked example: `LOCAL-REAL-001`

The existing offline repository fixture in
[`benchmarks/repository_tasks/evidence_freshness/task.json`](../benchmarks/repository_tasks/evidence_freshness/task.json)
pins a Gravitas commit under MIT and gives this public task description:

> A write record with a missing or invalid timestamp must not allow prior
> validation evidence to be considered fresh. Preserve correct freshness
> decisions for well-formed records.

A preregistered probe prompt would include only `LOCAL-REAL-001` and those
three sentences. Its frozen reference is the historical fix after the pinned
base commit; the model sees neither that patch nor the public evaluator during
the probe. The response would be saved first, then reviewed against the
reference using the rubric above. This is a procedure example only: the probe
has **not been run**, no model revision or result is recorded, and the fixture
is public rather than a secret holdout.
