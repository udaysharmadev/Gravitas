# Gravitas 5.0 implementation status

Reviewed against `main` at `9d8f578d3d67b7e483bfcba52d4ee0ad1d14d14c`
(2026-12-12), including the 5.0 research coverage merged in PR #207, PR #188's
runtime baseline, PR #189's provisional session fixes, PR #192's versioned
OpenCode V2 lifecycle, PR #193's mutation-generation freshness checks, and
PRs #209/#210's clean wheel and sdist installation coverage.
This page is a concise index of merged scope and evidence still required;
issue closure by itself is not a release-readiness signal.

## Implemented or documented

- **Runtime and benchmark integrity:** required-validator freshness, recovery
  evidence, seeded hidden-validator handling, result/schema checks, and
  deterministic bundle validation have implementation and test coverage.
- **Context and recovery:** task-conditioned scout (#60), bounded
  failure-guided recovery (#61), and flag-gated progressive disclosure (#81)
  are implemented. Seeded retrieval fixtures are not controlled model
  evaluations.
- **Verification and diagnostics:** the opt-in adversarial verifier (#62) has
  a 10-variant synthetic diagnostic corpus; the trace linter (#63) is
  diagnostic-only; the offline optimizer research (#69) defines guardrails but
  does not run proposals.
- **Candidate selection:** the opt-in 2–5-candidate patch tournament is merged
  in #184. It selects on full validator results first and retains candidate
  trajectories and cost accounting. No paired model win-rate or overhead
  result is available.
- **Host and repository fixtures:** OpenCode V1.18.23/V1.18.29 and source-derived
  V2.2.5 fixtures (#65, #192), normalized path handling (#71), and the pinned
  MIT BF-006 development task (#66) are present. The current source's BF-006
  baseline and a scoped historical reference fix were evaluated offline; all
  four fix criteria pass. An installed OpenCode 2.2.5 CLI also loaded the V2
  shim and completed one successful read through a loopback mock provider,
  recording session/call-bound evidence. These checks do not establish a
  secret holdout, real model result, broad live host compatibility, or runtime
  behavior for other tool events.
- **Research:** full-text reviews for the eight papers in #64 and three
  additional papers named by the 5.0 brief (11 distinct papers), four pinned
  competitor source teardowns (#72), and a 35-report qualitative corpus (#73)
  are documented. The three linked local tests in the report corpus are
  synthetic analogues, not upstream reproductions.

## Open evidence gates

- **#67:** paired model runs for tournament win-rate delta and overhead.
- **#79:** 30-run ablation (six configurations × five runs), with a declared
  model budget and retained raw trajectories.
- **#81:** weak-backend A/B for solve rate, tokens per solve, and false
  completions.
- **Live host verification:** native Antigravity behavior remains unverified.
  OpenCode 1.18.23, 1.18.29, and 2.2.5 each exercised a read, edit intent,
  missing-file error, and outside-scope denial using a loopback mock provider.
  More complex event sequences and real model/provider trajectories remain unverified.
  See the [readiness board](../production-readiness.md).
- **Performance:** PR #188 records one hosted-runner p50/p95 baseline for CLI
  startup, read-only guard, PreToolUse, warm context compilation, 1,000-event
  ledger verification, a no-op validator run, and cold full-repository indexing
  ([raw Actions run](https://github.com/udaysharmadev/Gravitas/actions/runs/47679210546)).
  Real validator costs, live-host latency, cross-run variance, and task-level
  overhead remain unmeasured.
- **Release-grade benchmark:** real pinned repositories, independently held
  validators, enough paired tasks/runs, retained artifacts, and uncertainty
  analysis.
- **Installation matrix:** CI builds and clean-installs the wheel and sdist on
  Ubuntu Python 3.9/3.12/3.14 and Windows Python 3.12; the [PR #210 verification
  run](https://github.com/udaysharmadev/Gravitas/actions/runs/48965980502)
  passed. Upgrade/uninstall paths and other declared OS/Python/host combinations
  remain unverified; current CI evidence applies only to its tested matrix.

## Budget and evidence boundary

No provider-backed model evaluation is recorded here. Issues #67, #79, and
#81 remain open for their model-evidence acceptance criteria; the required
model/API budget has not been authorized. Deterministic fixtures, source
reviews, and passing CI checks do not establish comparative model gains,
competitor superiority, or release certification.
