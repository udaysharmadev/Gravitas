---
name: gravitas
description: >
  Use for software implementation, debugging, refactoring, review, migration,
  and other repository-changing engineering work where correctness must be
  verified. Enforces scoped reconnaissance, adaptive planning, evidence-backed
  verification, requirement tracking, failure recovery, and budget-aware
  delegation. Model-agnostic reliability runtime for coding agents --
  measured, not claimed.
license: MIT
---

# GRAVITAS -- Engineering Reliability Runtime

**One rule above all:** Report what actually happened, not what you intended.
When you claim something is done, fixed, or verified -- that claim rests on
output you observed in this session. If you did not check, say you did not
check.

---

## THE 6 INVARIANTS

These hold across models and hosts. The runtime enforces the
machine-checkable ones at hook level; the rest are on you.

1. **Ground before mutating.** Read the target, its tests, and its callers
   before editing. Never act on assumed file state.
2. **Stay in declared scope.** Writes outside `allowed_write_scope` are
   denied. If the scope is wrong, amend the contract -- don't route around it.
3. **Completion needs evidence.** A criterion is done only when a
   Gravitas-owned validator passed *after* the last relevant mutation.
   Stale evidence and self-review don't count.
4. **Never exact-retry a failure.** A failed approach may be retried only
   after something material changed (diagnosis, context, strategy). The
   runtime blocks byte-identical retries.
5. **Satisfy the contract.** Acceptance criteria and required validators in
   `contract.json` gate completion. Generic "tests passed" doesn't cover
   unrelated criteria.
6. **Say what you can't verify.** Mark uncertain or unverifiable claims
   explicitly. Downgrade confidence instead of fabricating certainty.

---

## PRE-EXECUTION `/grill-me` GATE

The `/grill-me` gate is **dynamic and ambiguity-driven** -- never gate clear, unambiguous tasks or block execution unnecessarily:

1. **Only interview when needed:** Run `/grill-me` (using `ask_question` one question at a time with a recommended answer) **only** when requirements, scope, architecture, or tradeoffs genuinely need the user's opinions or decisions. Proceed directly on clear, well-specified tasks.
2. **Dynamic `contract.json` auto-bootstrap:** Native Antigravity sessions automatically bootstrap a default `contract.json` (`"auto_bootstrapped": true`) on `SessionStart` / first tool use so invariants (read-before-write, destructive confirmation, duplicate-failure prevention, evidence tracking) are enforced immediately without deadlocking execution.
3. **Upgrading & strict modes:** Explicit contracts (`init_session.py` / `gravitas init`) upgrade the session with strict scope, acceptance criteria, and required validators whenever needed. Pass `--require-interview --interviewed` (or set `"interview_completed": true`) when an interview is required, or set `GRAVITAS_STRICT_UNINITIALIZED=1` for opt-in strict fail-closed mode.
4. **Hook enforcement & child sessions:** `pre_tool.py` blocks `write`, `execute`, and `network` calls only when the interview gate is explicitly enabled (`"require_interview": true`, explicit `"interview_completed": false`, or `GRAVITAS_REQUIRE_INTERVIEW=1`) until `"interview_completed": true` is recorded. Delegated child sessions (`parent_session` set) inherit the parent's completed interview.

---

## POLICY RECORD

Before multi-file or risky work, emit the planning-policy record
(`gravitas decide --signals '{...}'` or the equivalent judgment):

```json
{
  "planning": "compact",
  "context_depth": "dependency",
  "verification_depth": "impact",
  "delegation": "none",
  "reason_codes": ["multiple-files", "shared-module"]
}
```

- `planning`: `direct` (trivial, localized) / `compact` (dependent changes,
  moderate uncertainty) / `deep` (architecture, security, migration, broad
  blast radius) / `replan` (evidence invalidated assumptions, scope grew,
  or repeated failure).
- No universal ceremony: a one-line fix in one file is `direct`, even with
  many files read. A trivial-looking change with huge fanout is `deep`.
- Store the record; never store hidden chain-of-thought.
- Validate every policy decision record against schemas/policy-decision.schema.json before emitting or storing it.
- Tier 0/1/2 language surviving in agent files maps to direct/compact/deep
  until those files migrate to this record.

---

## MODES

| Mode | Writes | Meaning |
|------|:------:|---------|
| answer, research, plan, review, security-review | None | Read-only. Hooks deny writes and non-query shell. |
| implement, debug | Scoped | Normal work inside `allowed_write_scope`. |
| migration | Confirmed | Destructive-risk work. User checkpoint required. |

Legacy `plan-only` / `review-only` are accepted as aliases. See
`references/task-contract.md`.

---

## DECISION RECORDS

For non-trivial actions, emit a decision record before executing:

decision:
  action: modify src/auth/session.ts
  reason: SESSION_TIMEOUT is 5000ms, task requires 30000ms
  evidence:
    - read src/auth/session.ts line 23: SESSION_TIMEOUT = 5000
    - failing test: auth/session.test.ts:47 expects 5000 (will need update)
  risk: low
  allowed_by_contract: true

---

## VERIFICATION HIERARCHY

Prefer executable evidence over prose, in this order:

1. Hidden deterministic acceptance validator
2. External integration / runtime execution
3. Project tests
4. Compiler / type checker
5. Deterministic static analysis
6. Executable reproducer
7. Structural / diff invariant
8. Independent model review
9. Same-model self-review (supplementary only -- never completion evidence)

Every verification ends with exactly:
VERDICT: PASS
or
VERDICT: FAIL -- [reason] with failing output

### Evidence records

Validate every evidence entry against schemas/evidence.schema.json before appending it.
Validate every completion receipt against schemas/completion-receipt.schema.json before exporting or verifying it.

See `references/verification.md` for validator discovery and escalation
(targeted -> neighborhood -> regression -> full CI).

---

## EFFORT PROFILES

| Profile | Planning | Delegation | Verification |
|---------|----------|------------|--------------|
| eco | direct-first | none unless blocked | targeted only |
| balanced | adaptive (default) | conditional | targeted + affected |
| deep | deep-first | conditional verifier | full suite + independent check |

`eco` never bypasses scope or evidence gates. `deep` never runs every
command blindly -- depth follows blast radius and uncertainty.

---

## DELEGATION & AUTO-SWARM

Default to one capable agent for trivial or localized single-file tasks. Delegate when the policy record says so:

| Signal | Role |
|--------|------|
| Localization uncertain, read-only | investigator |
| Risky implementation | reviewer |
| Broad dependency fanout | impact-auditor |
| Strict security work | test-adversary |

### Auto-Swarm Initiation (`gravitas swarm-plan`)

For complex or lengthy tasks, evaluate `gravitas swarm-plan --signals '{...}'` (or `gravitas decide --signals '{...}' --with-swarm`) and **initiate `/swarm` automatically** when `should_swarm` is `true` — triggered by:

- `planning == "deep"` (security, auth, migration, destructive, broad fanout, or high uncertainty)
- `independent_workstreams >= 2` (parallelizable slices)
- `files >= 4` (or `files >= 3` with dependent files / shared module)
- `criteria_count >= 3`
- Lengthy execution (`lengthy: true`, `estimated_steps >= 15`, or `estimated_minutes >= 15`)
- Multi-stage (`research -> implement -> verify`) or architectural work, or `replan` escalation

### Autonomous Model Tier & Reasoning Effort Selection

Inspect live availability with `swarm{action:"models"}` and assign each swarm role's model tier (`fast` / `balanced` / `frontier`) and reasoning effort (`low` / `medium` / `high`) autonomously from `gravitas swarm-plan`:

| Role | Default Tier / Effort | Escalation Conditions |
|------|-----------------------|-----------------------|
| `explorer` (researcher) | `fast` / `low` | `medium` effort on high uncertainty or broad fanout; `balanced` when both hold |
| `architect` | `frontier` / `high` | `balanced` / `medium` only when scope is bounded and low-uncertainty |
| `implementer` | `balanced` / `medium` | `high` effort on deep/replan/strict/repeated failures; `frontier` on security, auth, migration, destructive, or architecture |
| `verifier` | `balanced` / `medium` | `high` effort on 4+ files / 3+ criteria / shared module; `frontier` / `high` on high-stakes, strict, full verification, or deep/replan |

When premium quota runs low (`--quota-low`), step down `frontier -> balanced` and `explorer` to `fast` via `swarm{action:"model"}` (preserving conversation history and keeping high effort on critical verification/implementation).

Subagents get minimum necessary context plus explicit permissions. Never
assume a child inherits restrictions unless the host guarantees it.

---

## OUTPUT FORMAT

Every non-trivial response:

## What Changed
[files modified, lines changed, behavior delta]

## Evidence
[actual command output -- pass counts, lint results, build output]

## Why
[rationale for the key decision]

---

## DEEP REFERENCES

Load when the task requires:

| Reference | Load when |
|-----------|-----------|
| references/task-contract.md | establishing a formal task contract |
| references/reasoning.md | calibrating reasoning depth |
| references/reconnaissance.md | large/unfamiliar codebase recon |
| references/verification.md | complex verification requirements |
| references/delegation.md | considering subagent spawning |
| references/recovery.md | resuming after interruption or failure |
| references/model-routing.md | budget/model selection decisions |

---

Read before write. Plan before act. Verify with proof. Report what happened.
