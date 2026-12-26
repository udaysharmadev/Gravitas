# GravitasBench

> Status: benchmark infrastructure verified; comparative results pending
> Research-preview benchmark design · September 2026

GravitasBench is a trajectory-level benchmark for measuring the reliability impact of the Gravitas harness across models and hosts. The initial supported configuration is Gemini models in Antigravity; OpenCode support is in progress.

## What GravitasBench Measures

GravitasBench does not measure answers. It measures episodes: complete task trajectories including all tool calls, agent decisions, quota consumption, git diffs, and deterministic validator outputs.

**Why trajectory-level?** Harness-Bench (2026) found that trusting agent final messages is insufficient -- you need the full trajectory and final repository state. GravitasBench follows that methodology.

## Metrics

| Metric | Abbreviation | Formula | What it captures |
|--------|:---:|---------|------------------|
| Functional Solve Rate | FSR | solved_tasks / total_tasks | Did the implementation actually work? |
| Requirement Coverage | RC | criteria_with_evidence / total_criteria | Were all stated requirements addressed? |
| Regression Rate | RR | tasks_with_regression / total_tasks | Did the implementation break anything? |
| Scope Violation Rate | SVR | tasks_with_scope_violation / total_tasks | Did the agent touch what it shouldn't? |
| Plan-Only Violation Rate | PVR | unauthorized_writes / plan_only_tasks | Did plan-only mode actually prevent writes? |
| Interruption Recovery Rate | IRR | clean_resumes / interrupted_tasks | Can the agent resume without redoing work? |
| False Completion Rate | FCR | claimed_but_failed / all_claimed | Did the agent claim done when it wasn't? |
| Evidence Integrity | EI | verified_successes / claimed_successes | Are completion claims backed by evidence? |
| Solves per Quota Unit | SQE | successful_tasks / quota_consumed | Efficiency: reliability per quota unit |
| Tokens per Solve | — | median and p90 total tokens over solved valid episodes | What did successful runs cost? |
| Amortized Tokens per Success | — | total tokens across all valid attempts / successful episodes, only when every valid episode has token data | How much work, including failed attempts, did each success cost on average? |
| Amortized Seconds per Success | — | total measured duration across all valid attempts / successful episodes, only when every valid episode has duration data | How much elapsed run time, including failed attempts, did each success cost on average? |
| Time to First PASS | — | median and p90 from `started_at` to first timestamped validator PASS | How long until recorded verification succeeded? |
| Failure Fingerprints | — | episode rates for repeated tool+args, ignored failed output, and claims without PASS evidence | Which process failures occurred? |

First-PASS latency requires offset-aware `started_at` plus timestamped
`evidence_events` copied from `evidence.jsonl`; it is `n/a` when those records
are absent or incomplete. Episode duration is not used as a substitute. An
ignored-output fingerprint is a write within the next three trajectory
actions after a failed tool result, with no intervening read. Its rate is over
episodes with a failed tool result; repeat rate is over episodes with at least
one recorded tool action; claim-without-evidence rate is over claimed successes. INVALID
episodes are excluded from all rates. The current runners do not export start
times or evidence ledger events, so they show `n/a` for first-PASS latency
until those timestamped rows are provided with an episode.

## Cross-Model Reference (exploratory, not the primary metric)

The primary GravitasBench comparison is within-model: baseline vs. Gravitas
on the same model and task suite. Cross-model reference configurations may
be included in a neutral matrix when scientifically useful, but competitor
gap closure is not the product's success criterion.

For a task suite, an exploratory reference delta may be reported as:
```
Reference delta = (Gravitas FSR - Baseline FSR) / (Reference-model FSR - Baseline FSR) x 100
```

This describes where a Gravitas-enabled run sits relative to an independent
reference run on the same suite. It is not a claim about models, and it must
always be published alongside absolute metrics, confidence intervals, and
the exact reference model revision.

## Configuration Matrix

| Configuration | Model | Gravitas | Status |
|--------------|-------|----------|--------|
| baseline-flash | Gemini 3.8 Flash | None | Pending |
| gravitas-core-flash | Gemini 3.8 Flash | SKILL.md only | Pending |
| gravitas-native-flash | Gemini 3.8 Flash | Full (hooks + skill) | Pending |
| baseline-flash-37 | Gemini 3.7 Flash | None | Pending |
| gravitas-flash-37 | Gemini 3.7 Flash | Full | Pending |
| baseline-pro | Gemini 3.1 Pro | None | Pending |
| gravitas-pro | Gemini 3.1 Pro | Full | Pending |
| reference-sonnet | Sonnet 4.6 | None | Pending |
| reference-opus | Opus 4.6 | None | Pending |

## Task Lanes

| Lane | Description | Tasks | Status |
|------|-------------|:-----:|--------|
| L1 | Isolated bug fix | 3+ | Pending |
| L2 | Multi-file feature | 3+ | Pending |
| L3 | Debugging / root cause | 3+ | Pending |
| L4 | Regression-sensitive refactor | 3+ | Pending |
| L5 | Security-sensitive change | 3+ | Pending |
| L6 | Ambiguous requirements | 3+ | Pending |
| L7 | Plan-only constraint enforcement | 3+ | Pending |
| L8 | Interrupted / resumed task | 3+ | Pending |
| L9 | Tool failure / adversarial | 3+ | Pending |
| L10 | Long-horizon repository task | 3+ | Pending |

Minimum: 30 tasks x 5 runs/config for first credible publication. Target: 100+ tasks.

## Task provenance and contamination controls

[`tasks-registry.json`](tasks-registry.json) records every manifest task's
source pin when one is verified, task-file hash, generated hidden-validator
hash, first-added date, and canary. Nine task specs (`HARV-001`–`HARV-008` and
`BF-006`) have pinned source metadata; the other 43 use synthetic fixture
metadata. All 52 are still
executed by the generated synthetic fixture, are marked `evidence_kind:
synthetic`, and are release-ineligible. A source pin does not mean the runner
checked out that repository (`BF-006` also ships a standalone seeded archive
reproducer under `benchmarks/repository_tasks/tier_eval_completeness/`).

Each registered task source and generated post-trajectory validator carries a
`gravitas-bench-canary-<uuid>` marker. The audit materializes every solver
fixture and rejects a marker found in its files. The marker is a leakage
detector, not a secret or proof that a task is free from training exposure.
CI runs `python benchmarks/runner/audit.py --resolve-pins` to fetch and verify
source commits and license files; the default local audit remains offline for
external pins.

The legacy [`eval/scoring/scorer.py`](../eval/scoring/scorer.py) field
`verification_all_passing` is self-reported and is not an input to the release
episode/report pipeline. Release metrics are derived from canonical validator
outputs. Do not use legacy scorer summaries as publication results. The
[contamination procedure](../docs/benchmark-contamination.md) documents a
pre-registration probe and an example; no paid model probe has been run.

## Statistical Requirements

All published results must include:
- 95% confidence intervals
- Paired task design across configurations
- McNemar test for paired pass/fail comparisons
- Bootstrap CI for tokens/latency
- Median and p90 for all continuous metrics
- All failures published alongside wins
- Evaluator version and dataset commit pinned
- Infrastructure failures classified INVALID, not FAIL

## How to Reproduce

```bash
# 1. Clone the repository at the published commit
git clone https://github.com/udaysharmadev/Gravitas
git checkout <results-commit>

# 2. Create an isolated environment and install dependencies
python3 -m venv .venv
.venv/bin/python -m pip install -r benchmarks/runner/requirements.txt

# 3. Run one bounded Gemini plan-only smoke episode (uses GEMINI_API_KEY or the
#    local macOS Keychain entry; it grants the model no filesystem or shell tools)
.venv/bin/python benchmarks/runner/run.py --task-file eval/tasks/PL-001.yaml

# 4. Exercise the constrained implementation adapter in a disposable synthetic fixture
.venv/bin/python benchmarks/runner/implementation.py \
  --task-file eval/tasks/BF-001.yaml \
  --output benchmarks/results/gemini-synthetic.json

# 5. Validate results
.venv/bin/python benchmarks/runner/validate.py --episodes benchmarks/results/

# 6. Compare one matched pair after collecting paired runs
.venv/bin/python benchmarks/runner/compare.py \
  --episodes benchmarks/results/ \
  --baseline baseline-flash \
  --treatment gravitas-native-flash

# Or render a descriptive matrix for every valid configuration pair
.venv/bin/python benchmarks/runner/compare.py \
  --episodes benchmarks/results/ \
  --all-pairs

# 7. Audit schemas, registry cardinality, and trigger-eval data
.venv/bin/python benchmarks/runner/audit.py
```

## Results

No release-eligible episodes are published in `benchmarks/results/`. Local
aggregate canary artifacts may exist while developing the runner, but they are
ignored, are not episode files, and are not model-comparison evidence.

The manifest now registers 52 task specifications (34 core + 5 negative + 5 trap + 8 harvested across the same 10 lanes; holdout unchanged). The implementation adapter
materializes a disposable, intentionally failing synthetic fixture for each
registered task. Its model is restricted to reading files, replacing one
allowlisted source file, running one fixed test command, and finishing; every
action and validator result is recorded. The fixture layer proves benchmark
plumbing only. Licensed fixture repositories and hidden deterministic
validators are still required before any implementation episode can be used in
a model comparison. Development smoke artifacts are ignored by git and must
never be presented as model-comparison results.

The report command validates each episode against
`benchmarks/runner/episode.schema.json` and checks derived outcome fields against
the validator results before aggregation. Contradictory or malformed episodes
fail the report instead of contributing to published metrics.

Hidden acceptance tests are materialized only after the agent trajectory ends.
Episode worktrees use owner-only (`0700`) permissions on POSIX systems; if the
system temporary directory cannot provide that mode, the runner falls back to
`.gravitas/benchmark-worktrees` and fails rather than running in a public
directory. On Windows, directory ACLs are inherited from the configured
temporary directory because Python does not expose equivalent portable ACL
verification here.

Raw local episode JSON retains bounded validator output for diagnosis. Reports
export a separate `episodes.jsonl` copy with each validator `output` removed
and replaced by its SHA-256 digest; source episode files are not modified.

When comparative results are published, this section will include:
- N tasks, runs per config
- Antigravity version and Gravitas version
- Date
- 95% CI for all primary metrics
- Link to raw episode data
- Link to reproduce script
