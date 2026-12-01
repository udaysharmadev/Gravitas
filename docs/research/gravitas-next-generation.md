# Gravitas Next-Generation Research Notes

Status: updated 2026-12-01. This file records historical local findings and
paper summaries plus a focused, source-level audit of the 11 system targets in
the Gravitas 5.0 brief. Ten public repositories are pinned below; Claude Code
is covered through its public documentation snapshot accessed on this date.
Only selected interfaces and documentation were inspected. No competitor was
installed or run, so this is not a complete feature-by-feature comparison or a
performance study. The paper notes remain abstract-level; the developer-report
corpus remains uncollected. Research coverage is still partial.

## 1. Historical local findings (code + tests, snapshot `9fe0839`)

These results were recorded against the earlier snapshot shown above. They are
not fresh verification of current `main`; current merged status is tracked in
the [production-readiness board](../production-readiness.md).

| # | Mechanism | What we confirmed | Gap it closes |
|---|-----------|-------------------|---------------|
| 1 | Schema-gated `cmd_report` **[verified local]** | `validate_episodes` without schema returned `[]` errors; crafted contradiction aggregated. Fixed + tested this session | Honesty gate (issue #27) |
| 2 | OpenCode read ledger **[verified local]** | Guard passed `reads=set()`; every existing-file edit denied. Shim now records reads per-session; guard enforces | Host parity F1 |
| 3 | Aggregate-skip in compare/metrics **[verified local]** | Raw glob + `KeyError` on stored aggregates. Fixed + tested | Bench robustness |
| 4 | Empty-report guard **[verified local]** | Empty input exited 0 with empty table. Now exit 1 | Anti-gaming |

## 2. Previously reviewed external findings (abstract-level; full text NOT reviewed)

- **Meta-Harness** (arXiv:2603.28052, Lee et al., 30 Mar 2026): outer loop over
  harness code; agentic proposer with filesystem access to prior candidates'
  source/scores/traces; +7.7pts text-classification at 4x fewer tokens; +4.7pts
  avg on 200 IMO problems across 5 held-out models; beats hand baselines on
  TerminalBench-2. Feeds the offline-optimizer design (#69): raw prior
  experience, not compressed feedback.
- **AHE** (arXiv:2604.25850, Lin et al., v4 18 May 2026): component/experience/
  decision observability; 10 iterations 69.7%->77.0% pass@1 Terminal-Bench 2,
  beats Codex-CLI 71.9%; transfers to SWE-bench-verified at 12% fewer tokens;
  **gains localize to tools/middleware/memory, NOT the system prompt**.
  Supports the deterministic-mechanism bias (#60, #61).
- **Adaptive Auto-Harness** (arXiv:2606.01770, Liu et al., v2 3 Jun 2026):
  evolution vs adaptation loss; harness tree + solve-time routing + human
  steering; a single densely-updated harness degrades on shifting streams.
  Supports routing over mutation + the human promotion gate (#69).
- **Source-code study** (arXiv:2609.00006, Barbaste et al., 15 Jul 2026):
  11 harnesses/~4M LOC incl. OpenCode — **no general agentic frameworks, no
  vector embeddings**; policy migrating prose->config; skills 9/11 vs MCP
  8/11. Validates the no-embedding default; host fixtures should pin
  config/skill surfaces (#65, #70).
- **Scaffold Effect** (arXiv:2607.22585, Vats & Golev, 8 Jun 2026,
  preliminary): harness choice -> up to **40x tokens/solved-task**; paired
  pass-rate diffs 0-8pp; failure fingerprints replicate across models.
  Supports paired under-budget reporting + the trace linter (#63).
- **Harness-Bench** (arXiv:2605.27922, Yao et al., v2 15 Oct 2026):
  106 sandboxed tasks, 5,194 trajectories; execution-alignment failures
  (reasoning decoupled from tool feedback/state/evidence/contracts); report at
  model-harness config level. Supports #61, #63 and bench methodology.
- **Harness-IF** (arXiv:2608.11727, Huang et al., 12 Aug 2026):
  Against-Prior Accuracy; all 12 models worse on against-prior rules
  (mean -5.81pp); precedence: system prompts, project files, user
  instructions **above** tool/skill descriptions. **Skill files are a
  low-precedence surface** — enforcement over prose; rules belong in project
  files where possible.
- **SWE-agent** (arXiv:2405.15793, Yang et al., v3 Nov 2024): ACI design drives
  behavior. Supports narrow file-edit ops + tool-feedback summaries.
- **OpenAI** ("Why SWE-bench Verified no longer measures frontier coding
  capabilities", Feb 2026, verified): 59.4% of audited tasks flawed (35.5%
  narrow, 18.8% wide) + verbatim gold-patch recall (contamination); recommends
  SWE-bench Pro. Direct input to the oracle audit in #66.
- **Agentless** (github.com/OpenAutoCoder/Agentless, 2.1k stars, MIT,
  verified): 3-phase localize->repair->validate, hierarchical fault
  localization, $0.34/issue on SWE-bench-lite. Shape mirrored in #60/#61/#67.

Rule (for the full-text pass in #64): for each paper record research question,
setup, finding, limitations, candidate Gravitas mechanism, existing equivalent,
cost, falsifiable experiment, and build/drop verdict. No paper counts until its
experiment section is read. Still unread: scaling agentic verifier (PMLR
v306), tool-augmented reasoning, search-based repair, test-time compute
allocation, differential/metamorphic testing, hierarchical retrieval, memory
compression, planning under uncertainty, model-router economics, prompt
injection vs agents, multi-agent vs single-agent empirical work.

## 3. System implementation audit (focused source sample, 2026-12-01)

The pins below identify the exact repository snapshots read. Findings describe
those source surfaces; README claims are attributed to the project, not treated
as independently measured facts. The earlier [project review](../project-review-2026-11-03.md)
contains the prior SWE-agent, Agentless, Aider, and OpenCode inspection notes.

### Solver runtimes and repository tools

- **SWE-agent** — commit [`3ea751c`](https://github.com/SWE-agent/SWE-agent/tree/3ea751c087f32b16e039a2233dd6eefecef325d5).
  The pinned agent source has configured message templates, action sampling,
  history processing, retry loops, model limits, and trajectory records; the
  prior review also read its tool configuration. This supports testing the
  action/observation interface as a runtime mechanism, not claiming that any
  one interface wins. The system was not executed here.
- **Mini-SWE-Agent** — commit [`04d809c`](https://github.com/SWE-agent/mini-swe-agent/tree/04d809ceab9df28f9adaed044884180159172930).
  Its pinned `DefaultAgent` keeps a message list, loops through step/query/action,
  applies configurable step, cost, wall-time, and consecutive-format-error
  limits, and saves the trajectory in `finally`. The README describes a
  bash-only, linear-history baseline. Its cost and simplicity claims were not
  reproduced. This is a useful minimal baseline for GravitasBench.
- **Agentless** — commit [`5ce5888`](https://github.com/OpenAutoCoder/Agentless/tree/5ce5888b9f149beaace393957a55ea8ee46c9f71).
  The earlier source review inspected localization, repair, and reranking
  stages. It is a staged repository-repair baseline against which to test
  whether Gravitas's extra planning and evidence work reduces false completion
  enough to justify its runtime cost; no comparison was run.
- **Aider** — commit [`5dc9490`](https://github.com/Aider-AI/aider/tree/5dc9490bb35f9729ef2c95d00a19ccd30c26339c).
  Its pinned `RepoMap` implementation has a configurable token cap, syntax-tag
  context, and a persistent tag cache. A falsifiable follow-up is to compare
  file-localization recall per context token against a no-map baseline on
  licensed tasks. No recall or speed advantage is claimed.

### Host runtimes and permission surfaces

- **OpenHands** — commit [`9aa6c2c`](https://github.com/OpenHands/OpenHands/tree/9aa6c2c3643b27ba617797cef9a51527dcef4330).
  The inspected Agent Canvas architecture describes a frontend talking to an
  Agent Server, optional automation and hosted services, and distinct local,
  mock, and packaged modes. It warns that local operation can expose the host
  workspace and points to Docker sandboxing. This is a UI/runtime-boundary
  source, not a full audit of the Agent Server execution loop.
- **OpenCode** — commit [`43a85e8`](https://github.com/anomalyco/opencode/tree/43a85e81ee284745b61c3866439eff722b2dd673).
  The pinned permission policy implements ordered last-match rule layers and a
  separate fallback for saved approvals; fallback does not replace explicit
  `allow` or `deny`. The existing Gravitas adapter still needs payload and
  live-version validation; OpenCode's own policy design does not establish
  Gravitas host parity.
- **Gemini CLI** — commit [`60f8082`](https://github.com/google-gemini/gemini-cli/tree/60f8082b14ffa7f10b608270232f3f57b5abbec8).
  Its checkpointing documentation describes a shadow Git snapshot plus
  conversation/tool-call history before file changes, with `/restore`; the
  setting is disabled by default. This suggests a recovery test for interrupted
  edits, but checkpointing does not itself prove a task or validator passed.
  The pinned README also records a product and account-scope transition, so
  results from older Gemini CLI configurations should not be generalized to
  the current CLI.
- **Codex** — commit [`51957a2`](https://github.com/openai/codex/tree/51957a2da59d330260046b92d5bed01b5a42d7b1).
  The inspected change serializes multiple declined command approvals before
  publishing a stopped turn and adds a regression test. The broader local
  harness/permission model is documented in the [Codex platform architecture](https://developers.openai.com/blog/codex-as-a-platform)
  and [sandbox guidance](https://developers.openai.com/api/docs/guides/agents-api/environments/security);
  the Agents API describes a managed harness and must not be conflated with
  the local CLI. No Codex or Gravitas comparative outcome was measured.
- **Claude Code** — official [agent-loop](https://code.claude.com/docs/en/how-claude-code-works),
  [permissions](https://code.claude.com/docs/en/permissions), [hooks](https://code.claude.com/docs/en/hooks),
  and [subagent](https://code.claude.com/docs/en/sub-agents) documentation,
  accessed 2026-12-01. The docs describe a gather-context/action/verify loop,
  configurable permission rules, lifecycle hooks, and subagents with separate
  context and permissions. Anthropic does not publish the Claude Code runtime
  source here, so this is a dated public-interface review, not source-code
  inspection.

### Workflow and portable instructions

- **Superpowers** — README at commit [`22f0b46`](https://github.com/obra/superpowers/tree/22f0b463e7a5e579904dd6211a520321035526f7),
  release v7.0.2. It describes an opt-in-by-installed-skills workflow from
  brainstorming and worktree setup through planning, TDD, review, and branch
  finishing. This is a workflow convention carried through skills; it is not
  evidence that every host mechanically enforces each step.
- **Agent Skills** — the authoritative `docs/specification.mdx` at commit
  [`83021e2`](https://github.com/agentskills/agentskills/blob/83021e2be457a9b6679148719c1f6074f0ad975e/docs/specification.mdx).
  It defines the portable `SKILL.md` directory/frontmatter format and describes
  progressive disclosure. `allowed-tools` is experimental and support may
  vary; format conformance does not imply permission enforcement.

### Implementation decisions and falsifiable checks

| Observation from inspected sources | Decision for Gravitas | Falsifiable next check |
|---|---|---|
| Small linear loops and staged solvers provide simpler baselines than a large harness. | Keep mechanisms small and reuse existing modules. | Compare fixed, licensed tasks with and without the evidence gate; measure false completion, solve rate, and added calls. |
| Repository maps, task-specific context, and linear transcripts expose different context tradeoffs. | Keep context selection deterministic and auditable; do not add embeddings by default. | Measure localization recall per input token against a no-map baseline. |
| Host permission models differ in ordering, event payloads, and recovery behavior. | Keep adapters version-aware and test explicit deny, ask, allow, missing-result, and interruption cases. | Run pinned fixtures for every supported host version before any compatibility claim. |
| Checkpoints preserve file snapshots and some conversation/tool state, while validator evidence serves a different purpose. | Treat restore state and proof-of-completion as separate records. | Interrupt before and after a validator, restore files, then assert that stale evidence cannot pass. |
| Workflow skills and portable skill specifications express process and metadata, not guaranteed enforcement. | Keep mandatory invariants in deterministic policy and validators. | Inject conflicting skill instructions and confirm configured policy still governs a tool action. |

These checks are proposals, not completed experiments. No performance result
from another project is attributed to Gravitas.

## 4. Developer-report corpus (0/30 collected)

The 5.0 brief requests at least 30 meaningful developer reports. None were
collected or classified in this update. The four supplied Reddit URLs remain
search leads, not counted reports. Future records must retain a canonical URL,
date, affected host/model version when stated, concise failure description,
evidence class (`anecdotal`, `corroborated`, or `locally reproduced`), and any
reproduction/fixture link. Reports must be deduplicated by incident and must
not be treated as prevalence estimates. Recurrent patterns to test include lost
context, repeated failed edits, wrong-file changes, dropped requirements, tool
loops, quota use, parallel conflicts, compaction loss, green tests with broken
behavior, false completion, silent hooks, and overbroad policy.

## 5. What NOT to build (standing)

- Vector-DB / embedding retrieval as a default dependency (privacy, cost).
- Agent swarms without measured benefit per task family.
- Mandatory planning ceremony for trivial tasks.
- Self-modifying harness without human promotion gate.
- New overlapping frameworks where a scoped fix to an existing module suffices.
