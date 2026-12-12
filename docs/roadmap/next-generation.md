# Next-Generation Roadmap

Parent epic: this file. Child issues are created on GitHub (links below) and
deduplicated against issue #27. Priority: P0 correctness/security/bench
blockers, P1 high-impact, P2 experimental, plus research/host/integration.
Checkboxes track completed bounded implementation or research scope on main as of
`ba2f711392fe2bfc00db67d5edc592967219431f`. Closing an issue does not imply that
live-host behavior, controlled model evaluation, or release acceptance is complete.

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
- [x] #76 Corpus contamination controls: the 52-entry task registry records task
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
- [x] #60 Task-conditioned context scout. The bounded `gravitas scout` path,
  file hashes, content-change re-resolution, and symptom-aware ranking are
  implemented in #156/#164. Ten seeded symptom-ranking cases score 10/10 for
  symptom-aware ranking versus 0/10 for graph-only ranking. These are
  deterministic development fixtures; controlled task solve-rate and token
  comparisons remain unmeasured.
- [x] #61 Failure-guided debugging protocol. The deterministic recovery CLI
  records hypotheses, hash-linked reproducer outcomes, failure classes, and
  bounded diagnosis/sample caps. Implementation scope is complete; controlled
  convergence and tool-call overhead remain unmeasured, and no live-model
  result is claimed.
- [x] #62 Adversarial verifier. The opt-in property/boundary checks and seeded
  diagnostic corpus are implemented. On 10 seeded variants, the corpus records
  a 1.00 catch rate (95% interval 0.7225–1.00) against a 0.80 point-estimate
  threshold and a 5,000 ms overhead cap. This small synthetic diagnostic is not
  an agent solve-rate result and its interval is wide.
- [x] #63 Trace linter — partial; diagnostic-only `gravitas trace-lint` covers
  repeated unresolved failures, unchanged repeated reads, and writes after
  validator PASSes. Current ledgers still cannot observe full tool-call volume,
  plan churn, or every completion/output contradiction.
- [x] #67 Bounded patch tournament implementation. PR #184 adds an opt-in,
  isolated 2–5-candidate path with full-validator-first selection, raw
  trajectories, and token/time accounting; the default single-run behavior
  remains unchanged. The measured win-rate and overhead acceptance criteria
  are still open in #67 pending paired model runs.
- [x] #69 Offline harness optimizer research/guardrail scope. The current
  artifact specifies falsifiable proposals, holdout separation, immutable
  security controls, and human promotion gates. It does not execute proposals
  or rewrite the runtime; an executable optimizer remains deferred.
- [x] #71 Canonicalize paths at record time. Stored paths are normalized for
  case, separators, and relative forms; cross-platform path behavior remains
  bounded by tested fixtures.
- [ ] #79 Ablation execution matrix: 6 flash configs x 5 runs, one licensed
  task (needs declared model budget).
- [x] #81 Progressive disclosure implementation. Flag-gated disclosure and
  symptom-aware scout support are merged in #155/#164. The weak-backend A/B
  remains unrun; matched-task solve rate, tokens per solve, and false
  completions are pending in #81.

## Research / replication tasks
- [x] #64 Harness-engineering literature verification pass: full-text
  reviews for all 8 issue #64 papers are recorded in
  [research notes](../research/gravitas-next-generation.md), with three
  additional papers named by the Gravitas 5.0 brief reviewed separately. The
  separate source-level competitor teardown (#72) and qualitative report
  corpus (#73) are also complete; their limits are stated below.
- [x] #72 Four pinned source-level teardowns: Agentless, SWE-agent, Aider,
  and OpenCode. Each compares 11 subsystems and lists source pointers and
  falsifiable follow-ups. No runtime comparison or performance ranking is
  claimed.
- [x] #73 Curated corpus of 35 public reports across five repositories and six
  failure classes. It contains 32 anecdotal summaries and three deterministic
  Gravitas tests labeled as synthetic analogues; no upstream incident was
  reproduced and the purposive sample is not representative.

## Host integration
- [x] #65 OpenCode V1.18.23 and V1.18.29 fixtures are tested. PR #192 adds
  version selection and a source-derived V2.2.5 fixture; PR #193 orders
  OpenCode validator freshness by mutation generation. Live host execution and
  an automatic Stop gate remain unverified.

## Beginner-friendly
- [x] #66 BF-006 seeded reproducible development task: pinned MIT source, four named validators, hidden validator outside the solver worktree, and saved baseline episode. The public-source limit means this is not a secret holdout or comparative model evidence.
