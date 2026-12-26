# Gravitas Reliability Root Cause Report

## Scope & Repository Boundary

- **Repository root:** `C:\Users\YashAggarwal\OneDrive - 7N A S\Desktop\gravitas1`
- **Branch:** `fix/subagent-claiming-and-windows-hooks`
- **Boundary:** All investigation, reproduction, implementation, tests, and reports live strictly inside the Gravitas repository. Lesson Forge was **not** modified.
- **Pre-existing uncommitted changes preserved:** Prior child-session lifecycle reconciliation edits (`child_session.py`, `post_tool.py`, `stop_gate.py`, `gravitas_cli.py`, docs, tests, `dist/gravitas-antigravity/`) and pre-existing untracked `Gravitas/` and `session/` directories were preserved intact.

---

## Problem A — Agent Delegation Failure (`invoke_subagent` blocked in provisional root session)

### Classification
- Blocking `invoke_subagent` in a provisional root session (`plugins/gravitas-antigravity/scripts/pre_tool.py`) is an **intentional security restriction**, pinned by `tests/test_provisional_formalize.py::test_provisional_root_rejects_delegation_and_points_to_formalize`.
- Without a formal task contract (`acceptance_criteria`, scope bounds, and validators), `derive_child_contract` cannot enforce scope containment, criterion-subset delegation, or validator-backed handoff.

### Confirmed Defects Around the Restriction
1. **Non-actionable recovery path (`pre_tool.py`, `session_start.py`):**
   - Both hooks printed literal `<id>` placeholder text (`gravitas formalize --conversation-id <id> --contract <file> (or --contract-json)`).
   - They assumed bare `gravitas` is on `PATH`. In this Windows environment, `shutil.which("gravitas")` is `None` and `Scripts\gravitas*` is empty.
   - They did not point to the always-available script fallback `python "<scripts>/init_session.py" --formalize --session-dir "<session-dir>" --contract <file>`.
   - They did not prefer `--contract <file>` over inline `--contract-json` on Windows PowerShell 5.1 (which strips inner double quotes inside single-quoted native-command arguments).
   - They did not explicitly warn against substituting inline self-review for required independent review.
2. **Unenforced `delegation_policy='required'` governance (`stop_gate.py`):**
   - `schemas/contract.json:64`, `init_session.py:21`, and `pre_tool.py:196` all accept `"delegation_policy": "required"`.
   - However, `stop_gate.py` never checked `delegation_policy == "required"`. A root session declaring `delegation_policy: "required"` could complete with zero delegated child sessions, with only cancelled/timed-out/incomplete children, or with `self_review` evidence alone.

---

## Problem B — Windows Long-Running Process Failure (Job Object termination & leaked descendants)

### Live Environment Probe (64-bit Win32 `ctypes`)
```text
IsProcessInJob(GetCurrentProcess(), None) -> ok: True, in_job: True, err: 0
QueryInformationJobObject(JobObjectExtendedLimitInformation):
  LimitFlags:          0x2800
  KILL_ON_JOB_CLOSE:   True   (0x2000)
  BREAKAWAY_OK:        True   (0x0800)
  SILENT_BREAKAWAY_OK: False  (0x1000)
```

### Empirical Reproduction Results
Executed directly on Windows (Python 3.12, 64-bit):

| Scenario | Observed Result | Root Cause |
|---|---|---|
| `DETACHED_PROCESS \| CREATE_NEW_PROCESS_GROUP` (no breakaway) inside `0x2800` Job Object | `pid=30072 alive_before_job_close=True alive_after_job_close=False` | Without `SILENT_BREAKAWAY_OK`, detached children remain bound to the shell's Job Object and Windows kills them when the shell exits. |
| `CREATE_BREAKAWAY_FROM_JOB \| DETACHED_PROCESS \| CREATE_NEW_PROCESS_GROUP` inside `0x2800` Job Object | `pid=27428 alive_before_job_close=True alive_after_job_close=True` | Explicit breakaway succeeds **only** when the parent Job Object permits `JOB_OBJECT_LIMIT_BREAKAWAY_OK`. |
| `CREATE_BREAKAWAY_FROM_JOB` inside `0x2000` Job Object (no `BREAKAWAY_OK`) | `DENIED 5 [WinError 5] Access is denied` | Runtime must probe `BREAKAWAY_OK` before attempting detached breakaway and fail closed with diagnostics instead of spawning a doomed child. |
| `validator_runner` legacy `proc.kill()` on parent with grandchild | `gc_pid=26568 alive_after_parent_kill=True` | `start_new_session=(os.name == "posix")` and `proc.kill()` killed only the direct PID on Windows, leaking grandchildren; `leftover_processes` was always `False` on Windows. |
| Dedicated nested Job Object + `TerminateJobObject` | `gc_pid=19504 alive_after_terminate=False` | Dedicated Job Object kills the entire descendant tree deterministically. |

### Confirmed Defects in Gravitas
1. **`validator_runner.py`, `repro_runner.py`, `adversarial_verifier.py`:** No Windows Job Object supervision; timeout/cancel killed only the direct PID (`proc.kill()` / `subprocess.run`), leaking grandchildren and never setting `leftover_processes=True` on Windows.
2. **Missing managed job runtime:** `init_session.py`, `session_start.py`, and `child_session.py` all initialized `state.json["background_tasks"] = []`, and `stop_gate.py:438` blocked on `status == "running"`, yet Gravitas had no managed runner providing:
   - Win32 Job Object probing and explicit breakaway enforcement,
   - persistent `stdout.log` / `stderr.log` redirection and durable exit-code metadata,
   - PID-creation-time checks against PID reuse,
   - cancellation, timeout, and crash/interruption reconciliation, or
   - duplicate-job prevention via deterministic `job_key`.

---

## Model Ownership Transparency

- **Helium (High) — Orchestrator:** Verified repo boundary, diagnosed & reproduced both defects, implemented the changes, and executed verification.
- **Carbon — Implementation:** Because `gravitas` is not installed on `PATH` in this environment, a mutating Carbon child session would be blocked from satisfying `gravitas validator --native` at its Stop gate. Implementation was therefore executed directly by Helium rather than pretending a mutating Carbon child ran.
- **Neon (`Gemini Neon (High)`) — Independent Reviewer:** Delegated as a real read-only advisory child session (`f230f4e3-e359-4d70-9502-5e68b9dbd6ac`) to independently audit delegation hooks, governance correctness, and the Windows process runtime.
