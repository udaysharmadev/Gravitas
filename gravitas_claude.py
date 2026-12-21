"""Translate Claude Code hooks into Gravitas policy decisions."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from gravitas_manage import safe_path


TOOLS = {
    "Read": ("view_file", "Path"),
    "Edit": ("replace_file_content", "TargetFile"),
    "Write": ("write_to_file", "TargetFile"),
    "MultiEdit": ("multi_replace_file_content", "TargetFile"),
    "Bash": ("run_command", "CommandLine"),
}


def _deny(reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def _context(payload: object) -> tuple[Path, str, str, dict]:
    if not isinstance(payload, dict):
        raise ValueError("hook payload must be an object")
    cwd, session, tool, args = (payload.get(key) for key in
                                ("cwd", "session_id", "tool_name", "tool_input"))
    if (not isinstance(cwd, str) or not Path(cwd).is_absolute()
            or not Path(cwd).is_dir() or not isinstance(session, str) or not session
            or tool not in TOOLS or not isinstance(args, dict)):
        raise ValueError("hook requires a workspace, session and supported tool input")
    key = "command" if tool == "Bash" else "file_path"
    if not isinstance(args.get(key), str) or not args[key].strip():
        raise ValueError(f"{tool} requires {key}")
    return Path(cwd).resolve(), hashlib.sha256(session.encode()).hexdigest(), tool, args


def _reads(root: Path, session: str) -> set[str]:
    from evidence_chain import file_sha256

    path = safe_path(root, ".gravitas/claude-code-events.jsonl")
    if not path.exists():
        return set()
    reads = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if (isinstance(row, dict) and row.get("session") == session
                and row.get("source") == "read" and isinstance(row.get("file"), str)
                and isinstance(row.get("sha256"), str)
                and file_sha256(Path(row["file"])) == row["sha256"]):
            reads.add(row["file"])
    return reads


def handle_hook(event: str, payload: object) -> dict:
    """Return Claude's hook response, preserving its normal permission flow."""
    from evidence_chain import file_lock, file_sha256
    from gravitas_action import canonical_path, normalize
    from gravitas_policy import MODE_ALIASES, MODES, action_fingerprint, evaluate_action

    try:
        root, session, tool, args = _context(payload)
        name, field = TOOLS[tool]
        mapped = {field: args["command" if tool == "Bash" else "file_path"]}
        action = normalize(name, mapped)
        if event == "post":
            response = payload.get("tool_response")
            if response is None or (isinstance(response, dict) and response.get("is_error")):
                return {}
            target = canonical_path(mapped[field], [root]) if tool != "Bash" else None
            if target is not None and not target.is_relative_to(root):
                return {}
            digest = file_sha256(target) if target is not None and target.is_file() else None
            if tool == "Read" and digest is None:
                return {}
            path = safe_path(root, ".gravitas/claude-code-events.jsonl")
            row = {"session": session, "source": "read" if tool == "Read" else "tool",
                   "tool": tool, "file": str(target) if target is not None else None,
                   "sha256": digest}
            lock = safe_path(root, ".gravitas/claude-code-events.lock")
            with file_lock(lock):
                with path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row, sort_keys=True) + "\n")
            return {}
        if event != "pre":
            raise ValueError("unknown hook event")
        contract_path = safe_path(root, ".gravitas/claude-code-contract.json")
        try:
            contract = json.loads(contract_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            contract = None
        if not isinstance(contract, dict):
            if action.mutation == "none" and action.kind != "write":
                return {}
            return _deny("Gravitas Claude contract is missing or invalid.")
        mode = contract.get("mode")
        scope = contract.get("allowed_write_scope")
        if (not isinstance(mode, str) or mode not in MODES | set(MODE_ALIASES)
                or not isinstance(scope, list) or not scope
                or any(not isinstance(item, str) or not item for item in scope)):
            return _deny("Gravitas Claude contract has an invalid mode or write scope.")
        decision, reason = evaluate_action(
            action, mode=mode, allowed_scope=scope,
            forbidden_scope=contract.get("forbidden_scope", []),
            reads=_reads(root, session), failed_fingerprints=set(), roots=[root],
            fingerprint=action_fingerprint(name, mapped))
        if decision == "allow":
            return {}
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                       "permissionDecision": "ask" if decision == "force_ask" else "deny",
                                       "permissionDecisionReason": reason}}
    except (OSError, ValueError, TypeError, KeyError) as error:
        return _deny(f"Gravitas could not verify the hook request. {error}") if event == "pre" else {}
