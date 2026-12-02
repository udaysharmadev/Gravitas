"""Conversation-scoped session lookup shared by Gravitas runtime hooks.

Antigravity hooks may include ``conversationId``.  The runtime hashes that value
for its on-disk directory name so concurrent conversations cannot select the
newest unrelated session and the raw host identifier is not written to disk.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
from datetime import date, datetime, timezone
from pathlib import Path


SESSION_ROOT = Path(".gravitas") / "sessions"


def _write_json_if_absent(path: Path, payload: dict) -> bool:
    """Atomically publish JSON at ``path`` without overwriting an existing file.

    Writes the complete document to a unique sibling temp file first, then
    hard-links it into place so concurrent hooks never observe a zero-byte or
    half-written file. Falls back to exclusive create on filesystems without
    hard-link support. Returns True when this call created ``path``.
    """
    serialized = json.dumps(payload, indent=2)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        tmp_path.write_text(serialized, encoding="utf-8")
        try:
            os.link(tmp_path, path)
            return True
        except FileExistsError:
            return False
        except OSError:
            try:
                with path.open("x", encoding="utf-8") as handle:
                    handle.write(serialized)
                return True
            except FileExistsError:
                return False
    finally:
        tmp_path.unlink(missing_ok=True)


def strict_uninitialized_enabled() -> bool:
    """Return True when uninitialized native conversations must fail closed."""
    return os.environ.get("GRAVITAS_STRICT_UNINITIALIZED", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def ensure_session_contract(payload: object) -> Path | None:
    """Auto-bootstrap a minimal session contract for a native conversation.

    Never overwrites an existing (or corrupt) ``contract.json`` or existing
    session files. Returns the session directory when a conversation key is
    present, or ``None`` otherwise.
    """
    key = conversation_key(payload)
    if not key:
        return None
    session_dir = SESSION_ROOT / key
    contract_path = session_dir / "contract.json"
    if contract_path.exists():
        return session_dir

    session_dir.mkdir(parents=True, exist_ok=True)
    task_id = f"auto-{key}"
    contract = {
        "task_id": task_id,
        "session_key": key,
        "mode": "implement",
        "objective": "Auto-bootstrapped native Gravitas session",
        "acceptance_criteria": [],
        "allowed_write_scope": [],
        "validators": [],
        "required_validators": [],
        "risk_level": "low",
        "budget_profile": "balanced",
        "budget": "balanced",
        "auto_bootstrapped": True,
    }
    if not _write_json_if_absent(contract_path, contract):
        return session_dir

    state_path = session_dir / "state.json"
    if not state_path.exists():
        now = datetime.now(timezone.utc).isoformat()
        initial_state = {
            "task_id": task_id,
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
            "next_action": "Begin reconnaissance",
            "created_at": now,
            "last_updated": now,
        }
        _write_json_if_absent(state_path, initial_state)

    for ledger_name in ("evidence.jsonl", "failures.jsonl"):
        ledger_path = session_dir / ledger_name
        if not ledger_path.exists():
            ledger_path.touch()

    coverage_path = session_dir / "coverage.json"
    if not coverage_path.exists():
        _write_json_if_absent(coverage_path, {})

    return session_dir


def enter_workspace(payload: object) -> None:
    """Select the first host workspace before accessing relative runtime state.

    Plugin hooks run from the plugin root, not the user's workspace. Legacy
    payloads without workspace fields retain their current-directory behavior
    only when they are not executing from that plugin root.
    """
    if not isinstance(payload, dict):
        raise ValueError("hook payload must be an object")
    if "workspacePaths" in payload:
        roots = payload["workspacePaths"]
    elif "workspace_paths" in payload:
        roots = payload["workspace_paths"]
    else:
        if Path.cwd().resolve() == Path(__file__).resolve().parent.parent:
            raise ValueError("plugin hook has no workspace paths")
        return
    if not isinstance(roots, list) or not roots:
        raise ValueError("workspace paths must be a non-empty list")
    resolved = []
    for raw in roots:
        if not isinstance(raw, str) or not raw or not Path(raw).is_absolute():
            raise ValueError("workspace paths must be absolute directories")
        try:
            path = Path(raw).resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise ValueError("workspace path is unavailable") from error
        if not path.is_dir():
            raise ValueError("workspace path is not a directory")
        resolved.append(path)
    os.chdir(resolved[0])


def conversation_key(payload: object) -> str | None:
    """Return a stable, filesystem-safe key for an official host conversation ID."""
    if not isinstance(payload, dict):
        return None
    raw = payload.get("conversationId") or payload.get("conversation_id")
    if not isinstance(raw, str) or not raw:
        return None
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"conversation-{digest}"


def session_dir_for_payload(payload: object, *, create: bool = False) -> Path | None:
    """Resolve a conversation-scoped session, falling back only for legacy input.

    A payload that carries a conversation ID never falls back to another session.
    This is the isolation property required for concurrent conversations.
    """
    key = conversation_key(payload)
    if key:
        candidate = SESSION_ROOT / key
        if create:
            candidate.mkdir(parents=True, exist_ok=True)
        return candidate if candidate.is_dir() else None

    if not SESSION_ROOT.exists():
        if not create:
            return None
        key = f"legacy-{date.today().isoformat()}"
        candidate = SESSION_ROOT / key
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate

    sessions = sorted(
        (path for path in SESSION_ROOT.iterdir() if path.is_dir()),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if sessions:
        return sessions[0]
    if create:
        candidate = SESSION_ROOT / f"legacy-{date.today().isoformat()}"
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate
    return None
