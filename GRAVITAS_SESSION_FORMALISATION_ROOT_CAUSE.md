# Gravitas Provisional Session Formalisation — Root Cause Report

## 1. Repository Boundary & Diagnostic Evidence

- **Gravitas repository root:** `C:\Users\YashAggarwal\OneDrive - 7N A S\Desktop\gravitas1`
- **Branch:** `fix/subagent-claiming-and-windows-hooks`
- **Diagnostic-only Lesson Forge session (NOT modified):** `C:\code\lesson-forge\lesson-forge\.gravitas\sessions\conversation-47f37ad2d7b484da08501943`
  - Confirmed `provisional: true`, `advisory: true`, `acceptance_criteria: []`, `allowed_write_scope: ["C:\\code\\lesson-forge\\lesson-forge"]`.
  - Confirmed this session does **not** exist in the Gravitas repository (`.gravitas\sessions\conversation-47f37ad2d7b484da08501943` → `False`).
- **Pre-existing changes:** All prior working-tree modifications (child-session lifecycle reconciliation, Windows Job Object runtime, docs, tests, `dist/gravitas-antigravity/`) and untracked `Gravitas/` and `session/` directories were preserved untouched.

## 2. Complete Lifecycle Trace

1. **Root session creation / provisional bootstrap** (`session_start.py:bootstrap_root_session`):
   - Writes `state.json`, `evidence.jsonl`, `failures.jsonl`, `coverage.json`, and `contract.json` (`provisional: true, advisory: true, acceptance_criteria: []`).
   - **Defect found:** Wrote files without acquiring `.state.lock`, creating a race under concurrent `SessionStart` + `PreToolUse` initialization.
2. **Pre-tool hook delegation check** (`pre_tool.py`):
   - Reads `session_dir = session_dir_for_payload(payload)` (which returns relative `.gravitas\sessions\conversation-<hash>`).
   - Intentionally blocks `invoke_subagent` while `contract.get("provisional") is True` (pinned by `tests/test_provisional_formalize.py`).
   - **Defect found:** Suggested a **relative** `--session-dir ".gravitas\sessions\conversation-..."` with no `--workspace` flag!
   - **Defect found:** Unreadable/corrupt `contract.json` was not caught cleanly in `load_contract`, and missing `contract.json` was not distinguished from provisional sessions.
3. **Formalisation command resolution** (`gravitas_cli.py:cmd_formalize` and `init_session.py:main --formalize`):
   - Resolved relative `session_dir` against `Path.cwd()` — **not** the session's actual workspace!
   - **Critical root cause:** `formalize_session` unconditionally called `session_dir.mkdir(parents=True, exist_ok=True)`. Running the hook's relative command from a different directory (such as the Gravitas repo while the real session lived in Lesson Forge) **silently created a brand-new phantom session directory in the wrong repository**, leaving the real Lesson Forge session `provisional: true` forever!
   - Cross-workspace absolute `session_dir` failed with a generic error instead of identifying the session's real workspace and suggesting `--workspace <dir>`.
4. **Formalisation state transition** (`init_session.py:formalize_session`):
   - **Defect found:** Re-running `--formalize` on an already-formalised session unconditionally overwrote `formalized_at` and dropped extra keys from `state.json` (e.g., `verification_targets`).
   - **Defect found:** Re-running `--formalize` with a *different* contract silently replaced the active formal contract without requiring explicit `--replace`.
   - **Defect found:** `if promoted.get("advisory") is True and existing_contract.get("provisional") is True: promoted.pop("advisory", None)` silently stripped an intentional `advisory: true` flag from a formal read-only contract.
5. **Child session creation & execution**:
   - Once the real root session is formalised, `pre_tool.py` registers pending spawns, injects `[GRAVITAS-CHILD:<key>]`, `session_start.py` / first-hook fallback claims the child contract with restricted scope, and `stop_gate.py` reconciles completion cleanly.

## 3. Root Cause Summary

The failure was **not** that delegation restrictions exist on provisional sessions (that restriction is intentional security enforcement). The workflow broke due to:

1. **Relative `--session-dir` guidance without `--workspace`** in `pre_tool.py` and `session_start.py`.
2. **Unconditional `mkdir(parents=True, exist_ok=True)` in `formalize_session`** combined with `cwd`-relative resolution in `cmd_formalize` / `init_session.py --formalize`, enabling silent phantom session writes into an unrelated repository.
3. **Lack of idempotency, overwrite protection, and extra-state preservation** in `formalize_session`.
4. **Unserialized concurrent writes** in `bootstrap_root_session` (`.state.lock` missing).
5. **Coarse error discrimination** in `pre_tool.py` for missing vs corrupt vs provisional vs invalid-policy contracts.
