# Gravitas Reliability Fix Report

## Summary

Both Lesson Forge reliability incidents have been diagnosed, reproduced, permanently fixed inside the Gravitas repository (`C:\Users\YashAggarwal\OneDrive - 7N A S\Desktop\gravitas1`), covered by permanent regression suites, synced into `dist/gravitas-antigravity`, and independently approved by **Neon (`Gemini Neon (High)`)** with **`VERDICT: PASS`**.

Lesson Forge was **not** modified. All pre-existing uncommitted changes in the Gravitas repository were preserved.

---

## Files Changed (This Mission)

### New Source & Test Modules
- `plugins/gravitas-antigravity/scripts/process_runtime.py` (mirrored to `dist/gravitas-antigravity/scripts/process_runtime.py`)
  - 64-bit-safe cached Win32 Job Object helpers (`probe_job_object`, `create_job_object`, `assign_process_to_job`, `job_active_process_count`, `terminate_job`, `close_job_handle`).
  - `WaitForSingleObject(..., 0) == WAIT_TIMEOUT` liveness check (avoids `STILL_ACTIVE` / exit code `259` ambiguity) plus `GetProcessTimes` creation-time identity check against PID reuse (`process_alive_with_start_time`, `get_process_create_time`, `terminate_pid`).
  - `run_process_bounded` using `ExitStack`, dedicated Windows Job Objects (`KILL_ON_JOB_CLOSE`) / POSIX process groups (`start_new_session=True`), full-tree termination on timeout/exception, and leftover descendant detection on both POSIX and Windows.
  - Durable managed background job runtime (`start_job`, `_supervise`, `reconcile_jobs`, `job_status`, `cancel_job`) storing persistent `stdout.log` / `stderr.log` and atomic `meta.json` under `<session_dir>/jobs/<job_id>/`, mirrored into `state.json["background_tasks"]`.
  - Fail-closed detached breakaway: refuses `detach=True` with `JobBreakawayDeniedError` if `probe_job_object()` errors, returns unknown state, or reports `KILL_ON_JOB_CLOSE` without `BREAKAWAY_OK`; requests `CREATE_BREAKAWAY_FROM_JOB` only when permitted.
  - Lock-serialized `_supervise` and `start_job` metadata updates under `_jobs_lock` (re-reading `meta.json` and guarding terminal statuses against overwrite), `try...finally` `job_handle` cleanup, `TimeoutExpired` handling on teardown `proc.wait(timeout=5)`, strict `_JOB_ID_PATTERN` + containment checks (rejecting `.` and `..`), `MAX_JOB_TIMEOUT = 86400`, and duplicate-job prevention via `job_key`.
- `tests/test_delegation_governance.py` — permanent regression suite for Problem A (actionable recovery diagnostics, fallback `init_session.py --formalize`, `delegation_policy='required'` blocking self-review/cancelled/forged children, malformed policy fail-closed, and advisory root bypass prevention).
- `tests/test_windows_process_runtime.py` — permanent regression suite for Problem B (Win32 Job Object probe, detached without breakaway vs explicit `CREATE_BREAKAWAY_FROM_JOB`, fail-closed on disallowed breakaway and probe error, `run_process_bounded`/`validator_runner`/`repro_runner` grandchild termination & leftover detection, PID-reuse guard, managed job completion/exit codes/logs/dedup/timeout/crash recovery, and CLI `job probe|start|status|cancel` plus `--cwd` escape / `--job-id ..` rejection).

### Modified Source Files (and `dist/gravitas-antigravity/` mirrors)
- `plugins/gravitas-antigravity/scripts/pre_tool.py` — kept fail-closed blocking of `invoke_subagent` in provisional root sessions; replaced `<id>` placeholder with concrete `--session-dir`, added `init_session.py --formalize` fallback, recommended `--contract <file>` on Windows PowerShell 5.1, and warned against substituting inline self-review for required independent review.
- `plugins/gravitas-antigravity/scripts/session_start.py` — aligned provisional bootstrap `injectSteps` text with concrete `--session-dir`, `init_session.py --formalize` fallback, `--contract <file>` guidance, and self-review warning.
- `plugins/gravitas-antigravity/scripts/stop_gate.py` — calls `reconcile_jobs(session_dir)` before checking `state["background_tasks"]` (with actionable `gravitas job status`/`cancel` hints); validates `delegation_policy` strictly (fail-closed on malformed values) before any root `allow` return (including advisory roots); enforces `delegation_policy='required'` via `_verified_delegation_complete()` checking `_safe_child_dir`, child `contract.json`, `parent_session`, `child_registration_status == "complete"`, and `verify_with_anchor(child_dir)[0]`.
- `plugins/gravitas-antigravity/scripts/validator_runner.py` — delegates `run_bounded` to `process_runtime.run_process_bounded`.
- `plugins/gravitas-antigravity/scripts/repro_runner.py` — delegates `run_bounded` to `process_runtime.run_process_bounded`.
- `plugins/gravitas-antigravity/scripts/adversarial_verifier.py` — delegates sandboxed execution to `process_runtime.run_process_bounded`.
- `gravitas_cli.py` — added `gravitas job probe|start|status|cancel` subcommands with `confine_cwd(args.cwd)` enforcement.
- `dist/gravitas-antigravity/SHA256SUMS` — regenerated (`manifest_ok: True`, `66` entries).

### Deliverables
- `GRAVITAS_RELIABILITY_ROOT_CAUSE_REPORT.md`
- `GRAVITAS_RELIABILITY_FIX_REPORT.md`

---

## Independent Review (Neon — `Gemini Neon (High)`)

- **Round 1 (`VERDICT: FAIL`)**: Identified 2 Critical findings (`start_job`/`_supervise` metadata overwrite race; `delegation_policy='required'` bypasses via malformed policy, forged `state.json`, and advisory root early-return), 4 Important findings (`detach` fail-open on probe error; unconfined `--cwd` & `".."` `job_id`; `_supervise` handle leak / uncaught `proc.wait(timeout=5)`; `stop_gate.py` missing `reconcile_jobs`), plus minor improvements and test gaps.
- **All Critical/Important findings, minor runtime improvements, and test gaps were fixed.**
- **Round 2 (`VERDICT: PASS`)**: Neon re-verified every finding directly in the updated files and `dist/gravitas-antigravity/` mirrors and exited cleanly with **zero Stop-hook deadlock** under the reinstalled child-session lifecycle fix.

---

## Verification Evidence

All commands executed on Windows (Python 3.12, 64-bit):

- `python -m py_compile` on all modified scripts & `gravitas_cli.py` → exit `0`.
- `python -m unittest tests/test_delegation_governance.py tests/test_windows_process_runtime.py tests/test_bundle_manifest.py -v` → **`Ran 28 tests in 37.618s — OK`**.
- `$env:PYTHONPATH="tests"; python -m unittest tests/test_provisional_formalize.py tests/test_stop_gate_legacy_validators.py tests/test_child_lifecycle_reconciliation.py -v` → **`Ran 32 tests in 84.251s — OK`**.
- Prior pre-hardening runs in this mission (unchanged code paths):
  - `tests/test_adversarial_verifier.py` → **`15/15 OK`** (inside `task-275`).
  - `tests/test_lifecycle.py` + `tests/test_cli.py` → **all OK** (`Ran 97 tests in 286.150s — OK` including `test_stop_gate_legacy_validators` and `test_child_lifecycle_reconciliation`).
- `dist/gravitas-antigravity/SHA256SUMS` check → **`manifest_ok: True entries: 66`**.
- Live 64-bit Win32 Job Object probe & reproduction → confirmed `LimitFlags: 0x2800`, `KILL_ON_JOB_CLOSE=True`, `BREAKAWAY_OK=True`, `SILENT_BREAKAWAY_OK=False`, detached-without-breakaway killed on Job close, explicit breakaway survived, `BREAKAWAY_FROM_JOB` without `BREAKAWAY_OK` failed with `WinError 5`, legacy `proc.kill()` leaked grandchild, dedicated `TerminateJobObject` killed grandchild immediately.

---

## Remaining Limitations

1. **Installed plugin directory not modified in this mission** (strictly respecting the Gravitas-repository boundary): `C:\Users\YashAggarwal\.gemini\config\plugins\gravitas-antigravity` still needs syncing from `dist/gravitas-antigravity` to activate `process_runtime.py`, `pre_tool.py`, `session_start.py`, `stop_gate.py`, and runner updates in live Antigravity sessions.
2. **Model ownership note**: Because `gravitas` is not installed on `PATH` in this environment, a mutating `Carbon` child session could not execute `gravitas validator --native`; Helium implemented the changes directly while **Neon (`Gemini Neon (High)`)** performed the independent read-only review.
3. **Win32 `Popen` -> `AssignProcessToJobObject` window**: Python `subprocess.Popen` does not expose the child's primary thread handle for `CREATE_SUSPENDED` assignment, leaving a brief window before `AssignProcessToJobObject` executes if an ultra-fast child immediately spawns a grandchild.
4. **Full unexecuted suites**: The full `python -m unittest discover -s tests` suite and `scripts/check_built_package.py` were not executed in this mission.
5. **Pre-existing untracked directories**: `Gravitas/` and `session/` were already present in `git status` and were left untouched.
