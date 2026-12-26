#!/usr/bin/env python3
"""Gravitas SessionStart hook.

Claims a pending delegated-child contract when a new Antigravity conversation
starts. Parent sessions without a pending spawn are left untouched: the native
uninitialized-conversation guard remains fail-closed for them.

Input (stdin): Antigravity SessionStart payload.
Output (stdout): empty JSON object or injectSteps with systemMessage.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from child_session import claim_pending_child, has_child_marker
from evidence_chain import LockAcquisitionError, archive_stale_anchor, atomic_write_text, file_lock
from session_context import conversation_key, enter_workspace, session_dir_for_payload


def bootstrap_root_session(payload: dict) -> None:
    """Create a workspace-bounded provisional contract for a new root chat.

    Task-specific criteria cannot be safely inferred from a prompt, so this
    bootstrap permits scoped implementation but always finishes UNVERIFIED.
    Users can replace it with a formal task contract when strict evidence is
    required. Delegation is disabled while the contract is provisional.
    """
    key = conversation_key(payload)
    prompt = payload.get("lastUserInput")
    raw_roots = payload.get("workspacePaths", payload.get("workspace_paths"))
    if not key:
        return
    if not isinstance(raw_roots, list) or not raw_roots:
        return
    if not isinstance(raw_roots[0], str) or not Path(raw_roots[0]).is_dir():
        return
    # Session state is rooted at Antigravity's first workspace path, while
    # provisional write scope covers all valid active workspace roots.
    roots: list[str] = []
    for raw in raw_roots:
        if isinstance(raw, str) and Path(raw).is_dir():
            resolved = str(Path(raw).resolve(strict=True))
            if resolved not in roots:
                roots.append(resolved)
    if not roots:
        return
    objective = prompt.strip()[:4000] if isinstance(prompt, str) and prompt.strip() else "Workspace session"
    session_dir = session_dir_for_payload(payload, create=True)
    if session_dir is None:
        return
    with file_lock(session_dir / ".state.lock"):
        if (session_dir / "contract.json").exists():
            return
        try:
            archive_stale_anchor(session_dir)
        except OSError:
            pass
        now = datetime.now(timezone.utc).isoformat()
        contract = {
            "mode": "implement",
            "objective": objective,
            "acceptance_criteria": [],
            "allowed_write_scope": roots,
            "budget": "balanced",
            "advisory": True,
            "provisional": True,
            "session_key": key,
        }
        state = {
            "task_id": key,
            "session_key": key,
            "contract": "./contract.json",
            "phase": "recon",
            "completed_criteria": [],
            "pending_criteria": [],
            "files_touched": [],
            "known_failures": [],
            "read_files": [],
            "background_tasks": [],
            "impact_graph": {},
            "last_successful_action": None,
            "next_action": "Begin reconnaissance; formalize criteria for strict verification",
            "created_at": now,
            "last_updated": now,
        }
        # Publish supporting state before contract.json so contract.json remains
        # the atomic initialization marker for other hooks.
        atomic_write_text(session_dir / "state.json", json.dumps(state, indent=2), fsync=False)
        (session_dir / "evidence.jsonl").touch(exist_ok=True)
        (session_dir / "failures.jsonl").touch(exist_ok=True)
        atomic_write_text(session_dir / "coverage.json", "{}", fsync=False)
        atomic_write_text(session_dir / "contract.json", json.dumps(contract, indent=2), fsync=False)


def main():
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, TypeError):
        payload = {}
    try:
        enter_workspace(payload)
        claimed = claim_pending_child(payload)
        if claimed is None and isinstance(payload, dict) and not has_child_marker(payload):
            bootstrap_root_session(payload)
    except LockAcquisitionError as error:
        # Never bootstrap a standalone provisional root session when claiming a
        # delegated child failed due to lock contention; stay fail-closed.
        print(f"Gravitas SessionStart lock error: {error}", file=sys.stderr)
    except (OSError, ValueError):
        # A host hook must not crash the session. A failed claim leaves the
        # session fail-closed if initialization cannot be completed.
        pass
    contract_path = None
    try:
        session_dir = session_dir_for_payload(payload)
        if session_dir and (session_dir / "contract.json").is_file():
            contract_path = session_dir / "contract.json"
    except (OSError, ValueError):
        pass
    if contract_path:
        try:
            contract = json.loads(contract_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            contract = {}
        if contract.get("provisional") is True:
            scripts_init = Path(__file__).with_name("init_session.py").resolve()
            abs_session = session_dir.resolve() if session_dir else None
            workspace_ref = str(Path.cwd().resolve())
            session_ref = str(abs_session) if abs_session else "<session-dir>"
            print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": (
                "Gravitas created a provisional contract scoped to this workspace from the user's request. "
                "You may inspect and edit within that scope. Delegation is disabled until a formal contract is created "
                f"with `gravitas formalize --workspace \"{workspace_ref}\" --session-dir \"{session_ref}\" --contract <file>` "
                f"(fallback when `gravitas` is not on PATH: `python \"{scripts_init}\" --formalize --workspace \"{workspace_ref}\" --session-dir \"{session_ref}\" --contract <file>`). "
                "Prefer `--contract <file>` on Windows PowerShell 5.1. Do not silently substitute self-review for required independent review. "
                "Because no task-specific acceptance criteria or validators were inferred, report completion as UNVERIFIED; "
                "do not claim that Gravitas verified the task." )}}]}))
            return
    print(json.dumps({}))


if __name__ == "__main__":
    main()
