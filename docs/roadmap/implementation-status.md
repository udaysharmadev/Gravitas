# Gravitas 5.0 implementation status

Reviewed against `main` at `c945a3c36b3f58ff3979c7532cfbce9665454773` (2026-12-14), including the 5.0 research coverage merged in PR #207, PR #188's runtime baseline,
PR #189's provisional session fixes, PR #192's versioned OpenCode V2 lifecycle,
PR #193's mutation-generation freshness checks, PRs #209–#212's installation
and readiness updates, PR #213's documentation synchronization, and PR #214's
community-link verification record, PR #216's dated adoption snapshot, PR #217's safer release update check, readiness-index syncs in PRs #218 and #219, PR #220's Python distribution rename, PR #221's macOS package tests, PR #222's recorded package evidence, and PR #223's installed-version update fix.
This page is a concise index of merged scope and evidence still required; issue
closure by itself is not a release-readiness signal.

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
- **Installation and update:** `gravitas-agent-runtime` is the installed distribution while the CLI remains `gravitas`. PR #223 fixes `gravitas update` to read the renamed distribution's installed version; seven focused update-command tests and the post-merge main verification run passed. The published install and upgrade path remains open below.
- **Public project and community:** PR #216 preserves the Star History chart and adds a dated adoption snapshot with non-unique install-count disclosure. All 19 original community reel links remain preserved, with unverified creator and post details marked pending.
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
- **Package distribution identity:** source metadata now selects the candidate `gravitas-agent-runtime`; the `gravitas` PyPI project belongs to an unrelated spherical-harmonics package. The CLI command remains `gravitas`; PR #223 fixes installed-version lookup to use `gravitas-agent-runtime`, and the update checker reads this repository's stable GitHub Releases. The PyPI JSON endpoint returned 404 on 2026-12-13, indicating no registered project at check time; this does not reserve the name and it must be rechecked before the release candidate. The published install/upgrade path remains unverified. See the [release checklist](../release-readiness.md) and [readiness board](../production-readiness.md).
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
  Ubuntu Python 3.9/3.12/3.14 and Windows Python 3.12. PR #210's [verification
  run](https://github.com/udaysharmadev/Gravitas/actions/runs/48965980502) passed
  the clean installs; PR #212's [verification run](https://github.com/udaysharmadev/Gravitas/actions/runs/49004747234)
  also passed repeat installs and uninstall checks for both artifacts across
  that matrix. PR #221's [verification run](https://github.com/udaysharmadev/Gravitas/actions/runs/49106006002)
  passed the same artifact helper on macOS 15 arm64 with Python 3.14. The
  post-merge [main run](https://github.com/udaysharmadev/Gravitas/actions/runs/49106574647)
  passed all package and platform jobs. These checks do not establish an upgrade
  from an older release or cover the full release-candidate OS/Python/host matrix.

## Budget and evidence boundary

No provider-backed model evaluation is recorded here. Issues #67, #79, and #81
remain open pending a declared evaluation budget and their model-evidence
acceptance criteria. Deterministic fixtures, source reviews, and passing CI
checks do not establish comparative model gains, competitor superiority, or
release certification.

The package lifecycle helper also builds the pinned source baseline
`d10117b48053cd9dc1d39c1b6c53678d5320df72`, replaces it with each current
wheel and sdist in disposable environments, and restores the baseline. This
checks the distribution rename and rollback from local artifacts. It does not
verify a published release or a 5.0 release candidate.
