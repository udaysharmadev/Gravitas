# Concepts

## Contract

A machine-readable task declaration (`contract.json`): mode, objective,
acceptance criteria, `allowed_write_scope`, validators, and optional
policy dimensions (`schemas/contract.json`). The contract gates action
policy and completion. Amend it instead of routing around it.

## Policy

`gravitas decide --signals '{...}'` emits
`{planning, context_depth, verification_depth, delegation, reason_codes}`.
Levels: `direct` (trivial/localized), `compact` (dependent changes),
`deep` (architecture/security/migration/fanout), `replan` (evidence
invalidated assumptions). Risk and effort are independent dimensions;
explicit rules now, calibration from benchmark data later.

## Context

The Context Engine builds a cached repository graph (symbols, imports,
callers, tests, configs, co-change) and returns relevance-ranked,
depth-bounded file sets (`target` → `dependency` → `subsystem`).
Deterministic first; no vector database, no whole-repo dumps.

`gravitas context --root . --changed path.py --session-dir <session> --input-budget 8000 --output-budget 1024`
enables an opt-in compiler. It keeps the full contract, durable state,
failure and evidence logs, tracked Git diff, changed files, root `SECURITY.md`, and applicable
root and target-ancestor `AGENTS.md` files when present. Add repeatable
`--instruction <workspace-path>` options for relevant skill files or other
instructions. Missing or unsafe explicit references are reported. Host-level
instructions and active skill selection cannot be discovered by this CLI.
Related source files are selected in deterministic relevance order. Omitted
files, missing targets, unavailable diffs and budget conflicts are explicit. The estimate uses
pretty-printed JSON UTF-8 bytes divided by four, so actual model tokens can
differ. Output budget is reported for the host to apply; this CLI does not
enforce the host's context window. The output includes a provenance manifest
with SHA-256 digests and byte lengths for the contract, recovery inputs, diff,
instructions, retrieved files, and derived summary, plus the canonical
retrieval-index digest and explicit omission reasons. Unavailable inputs have
no digest and include a reason. Each source is captured individually, so the
manifest is not an atomic snapshot of concurrent filesystem changes. Git diffs
exclude untracked files, and diffs above four megabytes are reported as
unavailable. Source files above one megabyte or outside the workspace are not
included. Recovery files above four megabytes are reported as unavailable; an
oversized contract is rejected.

For a bounded read list without session compilation, use
`gravitas scout --root . --changed path.py --symptom "failure in parse_record" --budget-lines 400`.
The JSON result ranks changed and related files, assigns 1-based line ranges
within the hard line budget, records a SHA-256 for each selected source, and
lists omissions with reasons. Candidate hashes are checked against the cached
index; changed candidates are re-indexed and ranked again. Verify each returned
hash before reading its range because the workspace can change after scouting.
Passing the same `--root`, `--changed`, `--symptom`, and `--budget-lines`
options to `gravitas decide --signals '{...}'` lets the selected dependency
count inform `context_depth`; without `--changed`, policy behavior is unchanged.
Scouting is deterministic retrieval, not a model evaluation.

Passing `--disclosure`, `--disclosure-lines`, and `--symptom` to
`gravitas context` enables opt-in progressive disclosure: non-required files
start at their scout-indexed line window or chunk 1 with continuation tokens,
input budgets split across retrieval/evidence/history while retaining the
contract, and a compact `task_reminder` is attached. Use
`gravitas disclose --path <file> [--symbol <name> | --start-line N --end-line M | --chunk K | --continuation-token TOKEN]`
to read subsequent ranges, and `gravitas summarize --session-dir <session> --max-tokens N`
to degrade lower-priority session history fields within a token cap.

## Evidence

Every criterion is PENDING, SUPPORTED, PASS, FAIL, BLOCKED, or
UNVERIFIABLE. Only **fresh** Gravitas-owned validator evidence satisfies
the finish gate: a recorded write after the validator's starting ledger head
invalidates it, except for a matching native validator lifecycle whose source
snapshot is unchanged. OpenCode mutations use a byte-offset generation cursor
from the append-only completion ledger; the validator binds the existing log
prefix with a digest, and later or malformed mutation rows make the pass stale.
This ordering does not depend on wall-clock timestamps. Generic test output
and self-review never count. `gravitas summarize` shows the matrix;
`gravitas explain` narrates the deficit.

Recovery recomputes criterion status from the current contract and anchored
ledger instead of trusting cached coverage. An invalid or missing ledger
cannot produce a recovered PASS. OpenCode session directories contain only a
session ID hash, so recovery cannot filter their separate completion log and
reports evidence as unverified rather than claiming a PASS.

Before an allowed or approval-gated native mutation, the pre-tool hook
records an anchored mutation intent, invalidating earlier validation even
if the post-tool hook is absent. This is conservative when an action never
runs. Native file operations with a conversation ID require a valid host step
index; their matching post-tool event must precede validator execution. Native
mutating shell operations also require a valid step index, but their post-hook
does not prove that an asynchronous process has finished. They remain unsettled
until the host explicitly reports `fullyIdle: true`, at which point the stop
gate records an anchored recovery boundary and requires validation again.
Missing, mismatched, duplicated, or denied operations cannot yield fresh proof.
Legacy payloads without native conversation identity do not get this in-flight
protection.

The explicit `gravitas validator --native` form correlates a single owned
validator execution with its native pre-tool intent and post-tool event; see
[host instructions](hosts.md). It requires a captured Git snapshot. Local
fixtures exercise the correlation, but live host argument propagation remains
unverified. Ordinary shell commands are not exempted; if the host supplies no
idle signal, their unsettled intents cannot be reconciled automatically.

The validator runner records a digest of the starting contract and fails
the run if the parsed contract differs or is unreadable immediately after
execution. This comparison cannot detect a change that is reverted before
the second read. Completion requires the recorded digest to match the current
contract. Validator records without contract binding, a starting ledger
head, or snapshot status must be re-run.
Child validator results are supporting evidence; parent validators must run
against the parent contract for completion.
Delegation registration, child claims, handoffs, and post-invocation state
refreshes serialize their state updates through a per-session lock. Invalid
or missing child-session state blocks the stop gate rather than being treated
as an empty child list. Registration compares the canonical scopes of active
sibling delegates under the same lock. An overlapping or unknown active scope
causes a new implementation child to receive a read-only advisory contract
and a conflict notice in its prompt. Spawn requests inherit the parent's scope
by default; a child may request narrower paths, which are intersected with the
parent's scope. Mutating children inherit only the parent validators assigned
to their delegated criteria. A criterion without an assigned parent validator
cannot be delegated as implementation work and falls back to an advisory child.
Before a mutating child acts or hands off, its current scope is checked again
against active siblings, including older registrations with unknown scope.
This coordination depends on all state writers using the lock; it does not
isolate filesystem mutations by a parent, unrelated session, or external process.
Pending children are bound to their registered mode, scope, criteria,
validator assignments, and advisory status. Before a child executes, writes,
accesses the network, or delegates, the native hook checks its registration
and each current ancestor contract. Pre-existing child registrations without
this binding cannot exercise those capabilities or hand off; recreate the
delegation after upgrading. The handoff and stop gate also recheck the
registration, parent association, and current ancestor authority, so cancelled
or revoked work cannot be marked complete. When the host confirms a successful
`manage_subagents(Action="kill"|"kill_all")` call, `PostToolUse` reconciles
matching active child registrations to `cancelled` without downgrading already
`complete` children, deleting session directories/evidence, or invalidating
parent validator freshness. `complete_child_handoff` is idempotent for already
`complete` children whose evidence chain remains valid and still rejects
`cancelled`/`timed_out` handoffs. `gravitas cancel-children` (with optional
`--if-active`) revokes active registrations, `gravitas reconcile-children`
inspects (`--dry-run`) and reconciles orphaned registrations against host-reported
active IDs (`--active-id` / `--no-active` / `--child-key`), and child deadlines
expire them automatically. These actions deny future hook-authorized operations;
they cannot stop a process already owned by the host. Local tests cover these
policy paths, while live Antigravity scheduling and process behavior remain unverified. These checks
are hook policy, not isolation from external processes or concurrent contract
edits.

For Git worktrees, the validator runner compares content-based snapshots
of the index, tracked files, and unignored untracked files before and after
execution. An incomplete Git snapshot or a change between snapshots fails
the run. Completion and recovery recheck that Git identity from the recorded
working directory, confined to the invoking workspace. Ignored files,
changes reverted between snapshots, and non-Git workspaces are not covered
by this comparison. Edits racing the final check can still escape detection. In a
non-Git workspace the snapshot status is `not_git`, not proof of an unchanged
tree. Snapshotting is not filesystem isolation.

## Action policy

Normalized actions carry capability levels (`none/write/mutation/
destructive`). Read-only modes deny writes and non-query execution;
out-of-scope writes are denied including enumerable shell writes;
destructive operations require confirmation. Hooks are advisory policy,
not a sandbox — see `SECURITY.md`.

## Verification

Validator discovery (project config + binaries, never language
stereotypes) feeds escalation: targeted → impact → suite → full.
For changed files that are not indexed, a failed index read, source files that
cannot be indexed, a file-count limit, or truncated dependency results,
`gravitas validators` reports the uncertainty and recommends
the discovered suite validators. An empty catalog cannot supply a test suite.
Dependency edges are heuristic; a graph without these reported problems is not
proof that every dependency was found. Plans are recommendations, not executed
validation evidence.
Reproduction-first debugging (`gravitas repro --phase before/after`);
deterministic edge-case expansion for strict/security work. Reproducer
contracts may pin argv by ID; otherwise the after run must use the exact
command hash recorded by the most recent before run for that criterion.

## Recovery

Append-only evidence/failure ledgers rebuild durable state: objective,
criteria, scope, decisions, failed approaches with causes, validators,
risks, next action (`gravitas summarize`, `resume_session.py`).
