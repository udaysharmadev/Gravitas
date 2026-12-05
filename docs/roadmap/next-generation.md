# Next-Generation Roadmap

Parent epic: this file. Child issues are created on GitHub (links below) and
deduplicated against issue #27. Priority: P0 correctness/security/bench
blockers, P1 high-impact, P2 experimental, plus research/host/integration.
Checkboxes track implementation evidence from the `8b3d54a` baseline onward; they do not
claim that every linked issue has been closed or that host/release validation
is complete.

## P0 — Correctness / security / benchmark blockers
- [x] #27 Bench report pipeline never validates episodes — schema-gated
  `cmd_report`, empty/aggregate guards, and regression tests are on main.
- [x] #68 Self-consistent project-ledger rewrites are rejected against a
  user-local anchor. This does not protect against an attacker who can rewrite
  both the project and the user's anchor store; see the [failure atlas](../research/failure-atlas.md).
- [x] #70 Lifecycle fixture corpus + stale-shim detection. Fixtures and
  regression tests cover malformed payloads, aliases, interleaved sessions,
  slow-guard denial, uninitialized sessions, and installed OpenCode shim drift;
  `docs/hosts.md` records each event's failure behavior and live-host limits.

## P1 — High-impact engineering
- [x] OpenCode read-before-write parity — per-session read records and
  content-hash checks are covered locally; host-version and read-success
  limitations remain in the [readiness board](../production-readiness.md).
- [x] #57 Recovery guidance requires hash-checked re-reads after interruption,
  model change, failure resolution, or detected content changes.
- [x] #58 Reproducer IDs bind exact argv and criteria; after-runs require a
  hash-linked failing before-run with the same command and working directory.
- [x] #59 Unenumerable classified shell mutations append unknown-path writes
  and invalidate stale evidence; path-level scope containment remains outside
  the host hook threat model (see F5 in the [failure atlas](../research/failure-atlas.md)).
- [x] #74 Rule-precedence audit: the [register](../rule-precedence.md) maps
  rules to enforcement and limitations. Three machine-checkable rules now
  have schema-enforced boundaries for evidence entries, policy decisions, and
  completion receipts; each has a regression test that removes its skill text.
  Natural-language completion claims and confidence judgments remain
  explicitly unenforced in final prose.
- [x] #75 Scaffold metrics: solved-token cost, time to first validator PASS,
  and episode-level failure fingerprints, with fixture coverage and explicit
  n/a handling. These metrics add measurement support; comparative results
  remain blocked until an eligible paired study is run.
- [x] #76 Corpus contamination controls: the 48-entry task registry records task
  and validator hashes, canaries, source-status and license fields, and first-add
  dates. CI audits declared source pins/licenses and scans generated solver
  fixtures for canary leaks. The exposure-probe procedure is documented but
  unrun; synthetic tasks remain release-ineligible, and canaries are not proof
  that a model has not seen a task.
- [x] #77 Synthetic hidden-test artifact hardening: the validator runs after
  the trajectory in a private evaluation workspace against a copy of the allowed
  candidate file; it never enters the solver worktree, and report exports scrub
  validator output. This is not an OS sandbox or a blind holdout.
- [x] #78 OpenCode freshness: fsynced session/call-keyed mutation intents are
  stored before allowed edits, writes, patches, or shell commands; matching
  attempts dirty validator freshness even when the host later fails or stops.
  The shim does not infer successful mutations or validator passes from after
  hooks; completion remains manual.
- [x] #80 `resolve-failure` re-arms a retry but leaves completion blocked
  until required files are re-read and linked criteria have fresh validator
  evidence (see F8 in the [failure atlas](../research/failure-atlas.md)).

## P2 — Experimental (feature-flagged)
- [ ] #60 Task-conditioned context scout (deterministic retrieval, token budgets).
  The offline retrieval fixture covers ten pinned-repository tasks and reports
  precision/recall; synthetic symptom-ranking tests cover thirteen seeded
  scenarios. Keep open until a controlled scout-vs-baseline task run measures
  solve@12 and token use; neither outcome is claimed.
- [ ] #61 Failure-guided debugging protocol — the deterministic recovery CLI
  records hypotheses, linked reproducer outcomes, failure classes, and bounded
  diagnosis/sample caps. Keep open until a seeded control/treatment evaluation
  measures convergence and tool-call overhead; no live-model result is claimed.
- [ ] #62 Adversarial verifier (boundary/property/differential checks in sandbox).
- [ ] #67 Bounded patch tournament for hard bugs (2–3 candidates, isolated worktrees).
- [ ] #63 Trace linter — partial `gravitas trace-lint` support covers repeated
  unresolved failures, unchanged repeated reads, and writes after validator
  PASSes. Keep open for patterns that current ledgers cannot observe, including
  full tool-call volume, plan churn, and completion/output contradictions.
- [ ] #69 Offline harness optimizer (falsifiable contracts + human gate) — do not
  start before #63 lands.
- [ ] #71 Canonicalize paths at record time (`good first issue`).
- [ ] #79 Ablation execution matrix: 6 flash configs x 5 runs, one licensed
  task (needs declared model budget).
- [ ] #81 Weak-model progressive disclosure — evaluated on weak backends or dropped.

## Research / replication tasks
- [x] #64 Harness-engineering literature verification pass: full-text
  reviews for all 8 papers are recorded in
  [research notes](../research/gravitas-next-generation.md). This closes only
  the literature pass; competitor teardown #72 and developer-report corpus
  #73 remain separate open tasks.
- [ ] #72 Competitor teardown with pinned commits (reuse arXiv:2609.00006 taxonomy).
- [ ] #73 Developer-report corpus (anecdotal/reproduced/corroborated).

## Host integration
- [ ] #65 OpenCode V1.18.23 fixture and V1.18.29 source-derived signature fixture are tested; live cross-version host audits remain pending.

## Beginner-friendly
- [ ] #66 Seeded reproducible benchmark task (offline MIT fixture and saved baseline report; hidden-evaluator custody and a raw solver episode remain pending).
- [ ] #71 Canonicalize paths at record time (replaces the cross-platform matrix item).
