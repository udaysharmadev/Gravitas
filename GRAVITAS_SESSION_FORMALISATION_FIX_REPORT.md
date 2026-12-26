# Gravitas Provisional Session Formalisation — Fix Report

## Summary

The provisional session formalisation, workspace-isolation, and delegation-hook workflow has been fixed inside the Gravitas repository (`C:\Users\YashAggarwal\OneDrive - 7N A S\Desktop\gravitas1`, branch `fix/subagent-claiming-and-windows-hooks`), verified by Windows integration/regression suites, synced into `dist/gravitas-antigravity`, and independently approved by **both**:
- **Gemini Neon (High)** (`8bc87748-3420-4d40-ad2e-69c91614be87`) — **`VERDICT: PASS`**
- **Gemini Carbon (High)** (`9e998e1d-76b4-42b1-9b82-f2245948271d`) — **`VERDICT: PASS`**

Lesson Forge (`C:\code\lesson-forge\lesson-forge\.gravitas\sessions\conversation-47f37ad2d7b484da08501943`) was inspected read-only as diagnostic evidence and was **not** modified.

---

## Files Changed (This Mission)

### Source Files (mirrored to `dist/gravitas-antigravity/scripts/`)
- `plugins/gravitas-antigravity/scripts/init_session.py`
  - Added `resolve_formalize_target(*, workspace, session_dir, conversation_id, task_id, create)`:
    - Rejects empty/whitespace `--workspace` and nonexistent workspace directories.
    - Resolves relative `session_dir` against `--workspace` (default `Path.cwd()`), never accidentally against a wrong ambient directory.
    - Verifies containment on `session_dir`, `conversation_id`, and `task_id` (`.resolve().parent == sessions_root`, blocking symlink escapes and traversal).
    - Detects a valid absolute `session_dir` belonging to another workspace and emits an explicit `--workspace "<other_ws>"` diagnostic without redirecting.
    - Refuses to create a phantom session directory unless `create=True` (`--create`).
  - Hardened `validate_formal_contract`:
    - Rejects `advisory=true` and non-boolean `advisory` on formal root contracts.
    - Rejects `parent_session` and `child_key` in incoming formal contracts.
    - Validates `task_id` charset, `required_validators`, `optional_validators`, and explicit `allowed_write_scope: null` in read-only mode.
  - Hardened `formalize_session`:
    - Validates contract before creating any directory or acquiring `.state.lock`.
    - Rejects non-object `contract.json` / `state.json`, child `existing_state["parent_session"]`, and non-list `completed_criteria`.
    - Makes repeated identical formalisation an idempotent no-op (`already_formalized: true, changed: false`, preserving `formalized_at`).
    - Rejects overwriting an already-formalised session with a different contract unless `replace=True` (`--replace`).
    - Preserves extra `state.json` fields, existing `coverage.json` entries, `evidence.jsonl`, `failures.jsonl`, and honors `contract["task_id"]` over provisional `conversation-<hash>`.
  - Enforced mutually exclusive target flags (`--conversation-id` / `--session-dir` / `--task-id`) and contract flags (`--contract` / `--contract-json`), required explicit target in `--formalize`, and rejected `--workspace`/`--session-dir`/`--create`/`--replace` outside `--formalize`.
- `gravitas_cli.py`
  - Updated `cmd_formalize` and `formalize` subparser to add `--workspace`, `--create`, and `--replace`, delegating directly to `init_session.resolve_formalize_target` and `init_session.formalize_session`.
- `plugins/gravitas-antigravity/scripts/session_start.py`
  - Wrapped `bootstrap_root_session` in `file_lock(session_dir / ".state.lock")` and re-checked `contract.json` inside the lock.
  - Emits quoted absolute `--workspace "<abs>"` and `--session-dir "<abs>"` in provisional bootstrap guidance.
- `plugins/gravitas-antigravity/scripts/pre_tool.py`
  - Universal fail-closed denial on corrupt/unreadable/non-object `contract.json` (`if contract_error is not None:`) for **all** tools.
  - Eliminated dict-truthiness bypasses on empty `{}` `contract.json` for both the root `acceptance_criteria` delegation gate and `validate_child_authority`.
  - Strict boolean check for `advisory`, `"delegation_policy" in contract` (catching explicit JSON `null`), explicit missing-`contract.json` denial, and quoted absolute `--workspace` / `--session-dir` (plus `--create` when uninitialized) guidance.
- `plugins/gravitas-antigravity/scripts/stop_gate.py`
  - Strict `"delegation_policy" in contract` (catching explicit JSON `null`) and strict boolean `advisory` validation before root allow paths.
- `dist/gravitas-antigravity/SHA256SUMS` — regenerated (`manifest_ok: True`, `66` entries).

### Regression Tests & Reports
- `tests/test_session_formalisation.py` — 6 comprehensive tests covering:
  1. Wrong `cwd` phantom-session refusal (relative & absolute paths) and explicit `--workspace` with spaced paths.
  2. Repeated identical formalisation (idempotent no-op preserving `formalized_at`), `--replace` protection/override, and extra `state.json` preservation.
  3. Corrupt/missing/invalid contracts failing closed and traversal/missing-workspace validation.
  4. 8-thread concurrent `bootstrap_root_session` serialization.
  5. Complete 10-step acceptance scenario in an unrelated workspace path containing spaces (provisional denial → formalise → Carbon read-only delegation → restricted scope/write denial/self-formalise denial → child completion → root records completion → workspace isolation verified).
  6. Security hardening & CLI parity: corrupt `contract.json` denying `write_to_file`/`run_command`, empty `{}` denying `invoke_subagent`, non-object `[]` `contract.json`/`state.json` rejected, `advisory=true`/`"yes"`, `parent_session`, `delegation_policy=null`, `allowed_write_scope=null` rejected, `task_id` preservation, ledger preservation, `init_session.py` mutual exclusion, `session_start.py` restart persistence, `--create` behavior, `GRAVITAS_STRICT_UNINITIALIZED=1`, `forbidden`/`bogus`/`null` `delegation_policy` in hooks, and genuine non-circuit-breaker `delegation_policy='required'` root `stop_gate.py` verification (`assertFalse(stop_after.get("unverified", False))`).
- `GRAVITAS_SESSION_FORMALISATION_ROOT_CAUSE.md`
- `GRAVITAS_SESSION_FORMALISATION_FIX_REPORT.md`

---

## Independent Reviews

- **Neon (`Gemini Neon (High)`, `8bc87748-3420-4d40-ad2e-69c91614be87`)**:
  - Round 1: `FAIL` — caught critical fail-open regression on corrupt `contract.json` for non-delegation tools, empty `{}` dict-truthiness bypass, `advisory` validation gaps, `task_id` shadowing, `init_session.py` flag parity issues, and defense-in-depth gaps.
  - Round 2: **`VERDICT: PASS`**.
- **Carbon (`Gemini Carbon (High)`, `9e998e1d-76b4-42b1-9b82-f2245948271d`)**:
  - Separate read-only child session.
  - Round 1: `FAIL` — independently confirmed `pre_tool.py` defects + bonus hardening notes (`allowed_write_scope: null`, empty `--workspace`).
  - Round 2: `FAIL` (test-only) — production code PASS; identified 3 missing executable hook assertions in `tests/test_session_formalisation.py`.
  - Round 3: `FAIL` (test-only) — caught false-positive circuit-breaker `allow-unverified` in `(k)` caused by prior `continue` entries in `stop_gate.log` and dummy entry in `failures.jsonl`.
  - Round 4: **`VERDICT: PASS`**.

---

## Test Evidence

All executed on Windows (Python 3.12, 64-bit):

- `python -m py_compile` on `init_session.py`, `session_start.py`, `pre_tool.py`, `stop_gate.py`, `gravitas_cli.py` → exit `0`.
- `python -m unittest tests/test_session_formalisation.py tests/test_provisional_formalize.py tests/test_delegation_governance.py tests/test_bundle_manifest.py -v` → **`Ran 38 tests in 104.356s — OK`**.
- `python -m unittest tests/test_session_formalisation.py -v` (after Pass 3 test fix) → **`Ran 6 tests in 73.258s — OK`**.
- `$env:PYTHONPATH="tests"; python -m unittest tests/test_cli.py tests/test_stop_gate_legacy_validators.py -v` → **`Ran 50 tests in 60.613s — OK`**.
- `dist/gravitas-antigravity/SHA256SUMS` check → **`manifest_ok: True entries: 66`**.

---

## Remaining Limitations

1. **Global installed plugin directory not updated in this mission** (to stay strictly inside the Gravitas repository boundary): sync `dist/gravitas-antigravity` → `C:\Users\YashAggarwal\.gemini\config\plugins\gravitas-antigravity` when ready so live sessions in Lesson Forge and other workspaces pick up the new formalisation and `pre_tool.py` hardening.
2. **Existing Lesson Forge provisional session untouched**: `C:\code\lesson-forge\lesson-forge\.gravitas\sessions\conversation-47f37ad2d7b484da08501943` remains `provisional: true` as requested.
3. **Full unexecuted suites**: The full `python -m unittest discover -s tests` suite and `scripts/check_built_package.py` were not run in this mission.
4. **Pre-existing untracked directories**: `Gravitas/` and `session/` remain untouched in the working tree.
