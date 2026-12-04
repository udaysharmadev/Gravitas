# Gravitas Failure Atlas

Companion to `docs/research/gravitas-next-generation.md`. These findings use
`main` at `8b3d54a` plus the bounded trace-linter implementation described in
F10, reviewed on 2026-12-01. Status labels: **protected**
(current code and regression evidence prevent the reported failure within the
stated host and filesystem limits), **partial** (coverage is host-specific or
leaves a bypass), **open** (no mitigation).

## F1 — Read-before-write bypass on OpenCode — PARTIAL
- Trigger: edit an existing file on OpenCode without a prior read.
- Before: `gravitas_cli.py cmd_guard` passed `reads=set()` always, so every
  existing-file edit denied (fail-closed but unusable) — or operators disabled
  the check. Antigravity path (`pre_tool.py:57-73` + `post_tool.py:112-121`)
  was protected.
- Fix: `adapters/opencode/plugin/gravitas.js` appends `{session, file}` rows to
  `.gravitas/opencode-reads.jsonl` on `tool.execute.after` only when the read
  succeeded and a session id is present; `cmd_guard` loads rows by exact
  `conversation_id` match (`_load_opencode_reads`). Recording in `before`
  would authorize writes for reads that then fail, and empty-session rows no
  longer satisfy named sessions.
- Tests: `tests/test_opencode.py` read-then-allow, cross-session deny, corrupt-line skip,
  empty-session deny, same-session allow, after-hook success-only recording.
- Residual: shell-redirect reads still invisible; see F5.

## F2 — Contradictory episodes entered reports — PROTECTED
- Trigger: `functional_solve:true` + validator `FAIL` in an episode JSON.
- Before: `benchmarks/cli.py cmd_report` called `validate_episodes(dir)` with no
  schema (`validate.py:38` → `[]`), so contradictions aggregated as FSR 1.0.
  Tracked as issue #27.
- Fix: `validate_episodes` requires `schema` (raises); `cmd_report` loads
  `schemas/episode.schema.json` with `Draft7Validator`, rejects contradictions
  and empty datasets (exit 1).
- Tests: `test_report_rejects_contradictory_episode`,
  `test_report_rejects_empty_episodes`, `test_validate_episodes_requires_schema`.

## F3 — Aggregate artifacts poison compare/metrics — PROTECTED
- Trigger: stored aggregate array (`[...].json`) inside episodes dir.
- Before: `compare.py main` globbed raw JSON and crashed/mis-paired on lists;
  `metrics.aggregate` raised `KeyError` on missing `configuration`.
- Fix: `valid_pairs` + `compare.main` skip non-dict payloads; `aggregate` skips
  rows without `configuration`.
- Test: `test_compare_skips_aggregate_artifacts`.

## F4 — Empty report renders success — PROTECTED
- Trigger: `report --episodes <empty dir>` exited 0 with an empty table.
- Fix: `cmd_report` returns 1 with `Episode validation failed: no valid episodes`.
- Test: `test_report_rejects_empty_episodes`.

## F5 — Shell side effects escape scope/read tracking — PARTIAL
- Freshness protection: classified shell mutations with no enumerable target
  now append an unknown-path write event. `test_unknown_shell_write_invalidates_prior_validator_pass`
  exercises `python -c` file writes; `test_read_only_shell_command_preserves_validator_freshness`
  and `test_shell_write_invalidates_prior_validator_pass_end_to_end` cover the
  read-only and enumerable-redirect boundaries.
- Residual: Gravitas cannot contain arbitrary process side effects or apply
  path-level scope checks to targets it cannot enumerate. Hooks are not an OS
  sandbox, and TOCTOU races remain outside the threat model.

## F6 — Reproducer identity weaker than validator — PROTECTED
- Declared reproducers bind an ID to exact argv and criterion IDs.
  After-runs require a hash-linked failing before-run with the same argv and
  working directory. `test_after_reproducer_rejects_changed_command`,
  `test_after_reproducer_rejects_changed_working_directory`, and
  `test_declared_reproducer_rejects_unregistered_command` cover the boundary.

## F7 — Full-ledger rewrite undetected — PROTECTED (external anchor with limits)
- The latest ledger head is checked against a separate user-local anchor.
  `test_user_anchor_detects_rewritten_chain_and_truncation` and
  `test_stop_gate_rejects_self_consistent_unanchored_rewrite` verify that a
  project-level rewrite or truncation cannot pass the completion gate.
- Residual: an attacker who can rewrite both the project ledger and the
  user's anchor store can replace both. The hash chain is tamper-evident, not
  protection against control of the whole execution environment.

## F8 — Stale-context resume without mandatory re-verify — PROTECTED
- `resolve-failure` records the affected paths and criteria in anchored
  evidence. The stop gate blocks until the target is re-read and a linked
  criterion has a fresh owned-validator PASS. The regression
  `test_resolved_failure_blocks_completion_until_reread_and_fresh_pass`
  covers tampered resolution metadata, missing re-read, and missing fresh PASS.

## F9 — Recovery doc contradicts enforcement — PROTECTED
- `skills/gravitas/references/recovery.md` now requires hash-checked re-reads
  after interruption, model change, failure resolution, or detected content
  change. It also says `resolve-failure` only re-arms the retry and does not
  clear the completion gate. The relevant enforcement path is covered by
  `test_resolved_failure_blocks_completion_until_reread_and_fresh_pass`.

## F10 — Cumulative-effect / context-loss patterns unmitigated — PARTIAL
- `gravitas trace-lint --session-dir <dir>` reads bounded prefixes of the
  existing `evidence.jsonl` and `failures.jsonl` ledgers. It reports three
  deterministic patterns with fixed remediation: an identical unresolved
  failure fingerprint on its third attempt; at least four successful reads
  where half or more repeat the same content without an intervening write;
  and a criterion's latest validator PASS followed by a recorded write.
- The analyzer also reports excessive observed ledger actions, unproductive
  replanning signals, completion claims without a fresh owned validator PASS,
  high-impact or broad edits without a fresh PASS, and PASS records that
  contradict recorded exit, timeout, process, or output signals. The default
  observed-action threshold is 50 and can be adjusted with `--max-tool-calls`.
- Output contains pattern counts, confidence, and remediation only. It does
  not print commands, file paths, or failure text, and it never changes
  criterion state or gates completion. Tests cover every detector's exact
  remediation, secret/path omission, anchored resolutions, input limits,
  malformed rows, and contradiction handling.
- Residual: `failures.jsonl` is mutable and is labeled diagnostic-only.
  The output reports whether the evidence chain is anchored; evidence-based
  findings remain heuristic and are unverified when the chain is not anchored
  or the bounded input is incomplete. The host ledgers do not capture every
  tool call, reasoning step, plan revision, completion claim, or patch
  reversal. These new signals are therefore best-effort diagnostics over
  available records, not semantic loop detection or completion evidence.
