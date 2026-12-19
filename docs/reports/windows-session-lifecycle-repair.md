# Gravitas Windows Session Lifecycle Repair Report

## 1. Root Cause

Reproduced directly on Windows (`Python 3.12.10`, AMD64) inside the standalone Gravitas repository (`gravitas1`):

1. **Fragile Windows locking in `plugins/gravitas-antigravity/scripts/evidence_chain.py` (`file_lock`)**:
   - Opened `.state.lock` with `lock_path.open("a+b")` outside the retry loop, without `FILE_SHARE_DELETE`, and requiring `GENERIC_WRITE`. Any concurrent process holding `FILE_SHARE_READ`-only (e.g., Windows Defender, OneDrive sync, or Search Indexer) triggered an immediate `PermissionError: [Errno 13] Permission denied` on open (reproduced directly with a `CreateFileW(..., FILE_SHARE_READ)` holder).
   - Used `msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)`, which locks relative to the CRT stream position (`SEEK_CUR`) instead of an explicit offset. On a legacy 1-byte `.state.lock` file (confirmed present in `.gravitas/sessions/conversation-4d487dbbce604de5f3228113/.state.lock`, size=1), an unseeked `open("a+b")` lock operates on byte 1 instead of byte 0 (reproduced: mutual exclusion bypassed).
   - Collapsed Win32 `ERROR_LOCK_VIOLATION` (33), `ERROR_SHARING_VIOLATION` (32), and `ERROR_ACCESS_DENIED` (5) into generic `PermissionError: [Errno 13]`, with no typed lock exception to distinguish lock contention from corrupt session state.
   - Default `timeout=30.0` seconds exceeded the 10-second hook timeout in `plugins/gravitas-antigravity/hooks.json` (`SessionStart`, `PreToolUse`, `PostToolUse`, `Stop` = 10s; `PostInvocation` = 15s), causing contested hooks to be terminated by the host before writing `stop_gate.log` or returning JSON.
   - Unguarded `finally:` unlock (`msvcrt.locking(..., LK_UNLCK, 1)`) could mask body exceptions.
2. **Excessive `.state.lock` hold duration in `post_invocation.py`**:
   - Held `state_lock(session_dir)` across the entire `update_state_from_evidence()`, including `build_impact_graph()` → `gravitas_repo.get_index()` (file walk up to 20,000 files and `git log` with a 30s timeout), starving concurrent `complete_child_handoff`, `expire_children`, and `register_pending_spawns`.
3. **Windows `os.replace` race on `state.json`**:
   - `child_session.save_state()` used a fixed `state.tmp` filename and called `os.replace(temporary, state_path)` without retry while unlocked readers (`load_state`, `validate_child_authority`, `incomplete_children`) read `state.json`. Reproduced directly: **3/3 writer processes failed** with `PermissionError: [WinError 5] Access is denied`.
4. **Lifecycle error handling defects (Issues A, B, C)**:
   - **Issue A (`stop_gate.py:handoff_child`)**: Only caught `ValueError`, allowing `OSError`/`LockAcquisitionError` to escape to the generic `except Exception` crash handler without writing `stop_gate.log`, leaving the child marked `incomplete`.
   - **Issue B (`stop_gate.py:main`)**: Caught `(OSError, ValueError)` around `expire_children`, `incomplete_children`, and `validate_child_authority`, misreporting lock failures as `"child session state is invalid"` or `"delegation authority is missing, changed, or revoked"`.
   - **Issue C (`pre_tool.py:main`, `session_start.py:main`)**: `pre_tool.py` silently caught `(OSError, ValueError)` around `register_pending_spawns` and set `modified = []`, permitting `invoke_subagent` without injecting `[GRAVITAS-CHILD:...]`, which allowed the child conversation to bootstrap as a standalone provisional root session (`parent_session: null`).

## 2. Exact Files Changed

Canonical source files modified:
- `plugins/gravitas-antigravity/scripts/evidence_chain.py`
- `plugins/gravitas-antigravity/scripts/child_session.py`
- `plugins/gravitas-antigravity/scripts/stop_gate.py`
- `plugins/gravitas-antigravity/scripts/pre_tool.py`
- `plugins/gravitas-antigravity/scripts/session_start.py`
- `plugins/gravitas-antigravity/scripts/post_invocation.py`
- `plugins/gravitas-antigravity/scripts/post_tool.py`
- `plugins/gravitas-antigravity/scripts/init_session.py`

Rebuilt bundle artifacts (via `scripts/build-native-bundle.sh`):
- `dist/gravitas-antigravity/SHA256SUMS`
- `dist/gravitas-antigravity/scripts/evidence_chain.py`
- `dist/gravitas-antigravity/scripts/child_session.py`
- `dist/gravitas-antigravity/scripts/stop_gate.py`
- `dist/gravitas-antigravity/scripts/pre_tool.py`
- `dist/gravitas-antigravity/scripts/session_start.py`
- `dist/gravitas-antigravity/scripts/post_invocation.py`
- `dist/gravitas-antigravity/scripts/post_tool.py`
- `dist/gravitas-antigravity/scripts/init_session.py`

New regression test suite and report:
- `tests/test_windows_session_lifecycle.py`
- `docs/reports/windows-session-lifecycle-repair.md`

Pre-existing files preserved untouched:
- `Gravitas/` (untracked pre-existing directory)
- `.gravitas/sessions/` (historical evidence ledgers; verified read-only)
- Lesson Forge, Chapter 4, Chapter 6 (never accessed or modified)

## 3. Locking Implementation and Design Decisions

In `plugins/gravitas-antigravity/scripts/evidence_chain.py`:
- Added `LockAcquisitionError(TimeoutError)` (subclass of `OSError` for backward compatibility while enabling explicit `except LockAcquisitionError` handling). Attributes: `lock_path`, `timeout`, `last_error`.
- Changed default lock timeout from `30.0`s to `DEFAULT_LOCK_TIMEOUT = 5.0`s (safely under the 10-second hook timeout in `hooks.json`), overridable per call or via `GRAVITAS_LOCK_TIMEOUT` environment variable.
- Replaced `msvcrt.locking` on Windows with Win32 `ctypes` calls (`CreateFileW`, `LockFileEx`, `UnlockFileEx`, `CloseHandle`) using explicit `OVERLAPPED` byte range `[0, 1)`:
  - Opens with `FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE`.
  - Falls back to `GENERIC_READ` + `OPEN_EXISTING` if `GENERIC_READ | GENERIC_WRITE` hits `ERROR_SHARING_VIOLATION` (32) or `ERROR_ACCESS_DENIED` (5), preventing external read-only scanners (Defender/OneDrive) from breaking lock acquisition while still enforcing full `LOCKFILE_EXCLUSIVE_LOCK` mutual exclusion (verified between RO and RW handles across real processes).
  - Never writes sentinel bytes, preserving 0-byte lock files and maintaining wire compatibility with legacy `msvcrt.locking` byte-range lock callers.
  - Uses bounded retries with capped exponential backoff (`5ms` doubling up to `50ms`, clamped to deadline).
  - Releases via guarded `UnlockFileEx` + unconditional `CloseHandle` in `finally:` so exceptions never leak handles or mask original errors. Process termination (`TerminateProcess`) causes the Windows kernel to release the lock immediately.
- Made in-process `_thread_lock_for(lock_path)` acquisition bounded with `thread_lock.acquire(timeout=effective_timeout)`.
- Converted POSIX `fcntl.flock` acquisition to bounded non-blocking retries (`LOCK_EX | LOCK_NB`) raising `LockAcquisitionError` on deadline.
- Added `atomic_write_text()` (unique `tempfile.mkstemp` + `flush` + optional `fsync` + bounded Windows `os.replace` retry on `WinError 5/32` or `EACCES`, raising `LockAcquisitionError` on timeout) and `read_text_retry()` (bounded retry on transient Windows sharing conflicts). Applied retry logic to `_mark_anchor_pending()` as well.

## 4. Fixes for All Three Original Failures

- **Issue A — Child completion handoff failure**:
  - `child_session.complete_child_handoff` / `_propagate_child_evidence` preserve `LockAcquisitionError` instead of wrapping it into `ValueError`.
  - `stop_gate.handoff_child` now catches `LockAcquisitionError` and `OSError` (in addition to `ValueError`), returning `("continue", "child handoff blocked by parent state lock: ...")`, guaranteeing `stop_gate.log` is written and avoiding generic hook crashes.
  - `post_invocation.py` now computes expensive read-only evidence/impact-graph updates **outside** `.state.lock`, acquiring `.state.lock` only for the fast read-merge-write (preserving `child_sessions` and unioning `files_touched`/`read_files`), eliminating starvation of handoff hooks.
- **Issue B — Child expiry failure**:
  - `child_session.load_state` uses `read_text_retry` and re-raises `LockAcquisitionError` directly instead of converting it to `ValueError("session state is missing or invalid")`.
  - `stop_gate.py` catches `LockAcquisitionError` before `(OSError, ValueError)` around `claim_pending_child`, `expire_children`, `incomplete_children`, `load_state`, and `validate_child_authority`, emitting explicit lock-contention reasons while keeping genuinely corrupt `state.json` classified as invalid state.
- **Issue C — Incorrect standalone provisional session bootstrap**:
  - Removed silent `except (OSError, ValueError): modified = []` swallowing in `pre_tool.py` around `register_pending_spawns`. Any `LockAcquisitionError`, `OSError`, `ValueError`, or empty `modified` result now denies `invoke_subagent` fail-closed with an actionable diagnostic.
  - `child_session.register_pending_spawns` calls `expire_children` once before the loop and cleans up orphaned `pending-children/child-*.json` files if `register_child` fails.
  - `pre_tool.py` denies fail-closed on `LockAcquisitionError` during `claim_pending_child` without invoking `bootstrap_root_session`.
  - `session_start.py` logs `LockAcquisitionError` during `claim_pending_child` and refuses to call `bootstrap_root_session`, keeping the child uninitialized/fail-closed until retry succeeds.
  - `session_start.py` writes `state.json` and `coverage.json` before `contract.json` using `atomic_write_text` so `contract.json` stays the atomic initialization marker.
  - `post_tool.py` handles `LockAcquisitionError` during `claim_pending_child` cleanly with stderr diagnostics.
  - `init_session.py` uses `atomic_write_text` for formalization writes.

## 5. Windows Concurrency Test Results

Real Windows multi-process tests in `tests/test_windows_session_lifecycle.py` (`WindowsLockingTests`):
- `test_concurrent_lock_acquisition_zero_and_legacy_one_byte`: **PASS** — 8 processes × 25 increments = 200/200 with zero lost updates on both 0-byte and legacy 1-byte `.state.lock` files; 0-byte lock file stayed 0 bytes.
- `test_concurrent_locked_writers_and_unlocked_readers`: **PASS** — 3 writer processes × 60 updates + 4 reader processes × 250 reads = 180/180 with 0 `WinError 5` failures (previously 3/3 writers crashed).
- `test_file_share_read_only_holder_does_not_break_lock_acquisition`: **PASS** — Lock succeeds via `GENERIC_READ` fallback while an external process holds `FILE_SHARE_READ`-only, and blocks a second contender process with `LockAcquisitionError`.
- `test_bounded_timeout_and_exception_release`: **PASS** — Contender fails within bounded timeout (`0.35s`, `< 2.0s`) with `LockAcquisitionError` carrying `lock_path`; exception in critical section immediately releases the lock.
- `test_process_termination_releases_lock_immediately`: **PASS** — `TerminateProcess` (`proc.kill()`) while holding lock releases lock immediately for recovery.

## 6. Session Lifecycle Test Results

`tests/test_windows_session_lifecycle.py` (`WindowsSessionLifecycleTests`):
- `test_child_registration_and_handoff_complete_with_stop_gate_log`: **PASS** — Child binds to exact `parent_session` (not provisional), runs `validator_runner.py`, completes `stop_gate.py` concurrently with parent `post_invocation.py`, writes `stop_gate.log`, marks child `complete`, and passes `verify_with_anchor` on both parent and child.
- `test_issue_a_child_handoff_lock_contention_writes_stop_gate_log`: **PASS** — Under held parent `.state.lock`, child `stop_gate.py` returns `continue` with lock diagnostic and writes `stop_gate.log`.
- `test_issue_b_stop_gate_distinguishes_lock_error_from_corrupt_state_and_expires_child`: **PASS** — Under held lock, reports lock contention (not `"state is invalid"`); after lock release and expired TTL, marks child `timed_out` and allows stop; genuinely corrupt `state.json` still reports invalid state.
- `test_issue_c_failed_delegation_denies_and_never_bootstraps_provisional`: **PASS** — Held parent lock denies `invoke_subagent` with no orphaned pending file; held lock during child `session_start.py` / `pre_tool.py` prevents provisional root bootstrap; releasing lock allows retry claim under the correct parent.
- `test_interrupted_session_recovery_and_evidence_integrity`: **PASS** — 4 concurrent append processes (20 records) + truncated `state.json` recovered cleanly via `resume_session.py` with `evidence_integrity.valid == True` and 20 anchored ledger entries.

Regression and full suite results:
- `python -m py_compile ...` (all 8 modified scripts + new test file): **PASS** (exit 0).
- `python -m unittest discover -s tests -p test_windows_session_lifecycle.py -v`: **Ran 10 tests in 17.113s — OK**.
- `test_child_session.py`: **Ran 41 tests in 9.451s — OK (skipped=1)**.
- `test_v5_hardening.py`: **Ran 41 tests in 13.598s — OK (skipped=5)**.
- `test_provisional_formalize.py`: **Ran 13 tests in 10.693s — OK**.
- `test_lifecycle.py`: **Ran 34 tests in 29.899s — OK**.
- `test_bundle_manifest.py`: **Ran 16 tests in 3.215s — OK**.
- `python -m unittest discover -s tests`: **Ran 884 tests in 459.731s — OK (skipped=36)**.

## 7. Evidence Integrity Verification

Read-only verification of all 4 pre-existing local sessions in `.gravitas/sessions/` (no files modified or lock files touched):
- `conversation-2766a53570cfc8510690779c`: 97 entries — `chain=(True, 'chain valid')`, `anchor=(True, 'chain valid; ledger head anchored')`
- `conversation-3b4cb465df97adce9906a39e`: 184 entries — `chain=(True, 'chain valid')`, `anchor=(True, 'chain valid; ledger head anchored')`
- `conversation-4d487dbbce604de5f3228113`: 81 entries — `chain=(True, 'chain valid')`, `anchor=(True, 'chain valid; ledger head anchored')`
- `conversation-e8d03b959444953f0071c5c8`: 79 entries — `chain=(True, 'chain valid')`, `anchor=(True, 'chain valid; ledger head anchored')`

## 8. Remaining Limitations

- **Installed plugin copy not updated**: Per repository restrictions, only the standalone Gravitas repository (`plugins/gravitas-antigravity/scripts/` and `dist/gravitas-antigravity/`) was modified. The installed plugin under `%USERPROFILE%\.gemini\config\plugins\gravitas-antigravity\` still holds the older scripts until re-installed/synced from this repo.
- **Historical `parent_session: null` records**: Existing historical session records were preserved untouched and not retroactively rewritten.
- **Host-side `invoke_subagent` blocking**: The older comment in `pre_tool.py` noted that some host versions may ignore PreToolUse `deny` for `invoke_subagent`. Even if a host ignores the denial, our `session_start.py` and `pre_tool.py` claim checks prevent silent provisional root bootstrap when a marker is present; however, full fail-closed spawn blocking depends on the host honoring PreToolUse `deny`.
- **Skipped platform tests**: 36 tests in the full suite were skipped on this Windows environment (e.g., POSIX process-group tests and symlink tests requiring `SeCreateSymbolicLinkPrivilege` / Developer Mode).

## 9. Final Readiness Assessment

**Ready in standalone Gravitas repository (with deployment note).**

All acceptance criteria are met within the standalone Gravitas repository:
- Original Windows `PermissionError` / sharing-violation / legacy 1-byte lock / `os.replace` race scenarios are resolved and covered by real Windows multi-process regression tests.
- All three lifecycle issues (A: child handoff, B: child expiry & error classification, C: delegation registration & prevention of standalone provisional bootstrap) are fixed and verified.
- `dist/gravitas-antigravity/` and `SHA256SUMS` are rebuilt cleanly and match canonical sources.
- All **884** tests in the complete Gravitas test suite pass (`0` failures, `0` errors, `36` platform skips), and all 4 pre-existing local session ledgers remain intact and anchored.
- Before relying on these fixes in live Antigravity sessions, re-install/sync the updated plugin bundle from `dist/gravitas-antigravity/` into the user plugin directory.
