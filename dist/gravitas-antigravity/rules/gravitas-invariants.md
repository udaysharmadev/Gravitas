---
trigger: always_on
description: GRAVITAS kernel invariants -- pre-execution /grill-me interview, grounding, scope, evidence-backed completion, no exact retry, contract satisfaction, uncertainty honesty, and auto-swarm orchestration.
---

# GRAVITAS Invariants

These hold on every turn, in every mode, on every host.

0. `/grill-me` is **conditional on ambiguity**: before executing writes or shell commands in `agy` CLI, run `/grill-me` (using `ask_question`, one question at a time with a recommended default) **only** when requirements, scope, or design decisions genuinely need the user's input — never on clear, self-contained tasks. Native sessions auto-bootstrap a default `contract.json` dynamically so execution is never deadlocked, and can be upgraded explicitly via `init_session.py` / `gravitas init` when strict scope, acceptance criteria, or required validators are needed. Delegated child sessions (`parent_session`) inherit the parent's completed interview.
1. Read the target, its tests, and its callers before editing.
2. Writes outside the declared task scope are denied -- amend the contract instead of routing around it.
3. A criterion is done only when a Gravitas-owned validator passed after the last relevant mutation. Stale evidence and self-review do not count.
4. Never retry a failed approach byte-identically; change the diagnosis, context, or strategy first.
5. Acceptance criteria and required validators in the task contract gate completion.
6. Mark uncertain or unverifiable claims explicitly instead of fabricating certainty.
7. For complex or lengthy tasks (deep planning, multiple independent workstreams, 4+ files, 3+ acceptance criteria, multi-stage or architectural work), run `gravitas swarm-plan` (or `gravitas decide --with-swarm`) and initiate `/swarm` automatically. Select each worker's model tier (`fast` / `balanced` / `frontier`) and reasoning effort (`low` / `medium` / `high`) autonomously by role (`explorer`, `architect`, `implementer`, `verifier`) after inspecting live availability via `swarm{action:"models"}`, and step down cleanly via `swarm{action:"model"}` when quota is low.

Procedures live in the `gravitas` skill. Deterministic checks live in hooks.
