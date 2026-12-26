#!/usr/bin/env python3
"""Gravitas PostToolUse hook.

After every tool call:
1. Records tool execution to evidence ledger
2. Logs failures with retry fingerprint to failures.jsonl
3. Tracks file reads for read-before-write enforcement
4. Records affected files for impact tracking

Input (stdin): JSON with tool_name, tool_input, tool_output, success
Output: Side effects only (writes to .gravitas/sessions/)
"""
from __future__ import annotations
import json
import sys
import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from hook_runtime import ensure_jsonschema_runtime
from session_context import conversation_key, enter_workspace, session_dir_for_payload
from child_session import claim_pending_child, reconcile_terminated_children
from evidence_chain import (
    LockAcquisitionError,
    append_evidence,
    file_sha256,
    native_operation_id,
    resolution_links,
    verify_with_anchor,
)
from gravitas_action import (
    READ_TOOLS,
    WRITE_TOOLS,
    antigravity_envelope,
    canonical_path,
    classify_shell,
    target_file,
    workspace_roots,
)


def tool_call(payload: object) -> tuple[str, dict]:
    """Read the Antigravity 2.x hook payload, with v4-preview compatibility."""
    envelope, _ = antigravity_envelope(payload)
    if envelope is None:
        return "", {}
    return envelope.tool, envelope.args


def action_fingerprint(tool_name: str, tool_input: dict) -> str:
    key = json.dumps({"tool": tool_name, "input": tool_input}, sort_keys=True)
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def append_jsonl(path: Path, entry: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def record_evidence(session_dir: Path, entry: dict) -> None:
    """Append hook evidence without ever crashing the host hook contract.

    Ledger durability failures are unrecoverable here, but the hook must
    still answer `{}`; anchor-store failures are already downgraded to an
    ``anchor_pending`` flag inside ``append_evidence`` (fail-closed at the
    stop gate), so swallowing the residual ledger error only skips a
    record the gate would have required anyway.
    """
    try:
        append_evidence(session_dir, entry)
    except (OSError, ValueError):
        pass


SECRET_PATTERNS = (
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)([^\s,;]+)"), r"\1[REDACTED]"),
    (re.compile(r"\b(?:sk|rk|pk|ghp|github_pat)_[A-Za-z0-9_-]{8,}\b"), "[REDACTED_SECRET]"),
    (re.compile(r"(?i)\b([A-Z][A-Z0-9_]*(?:TOKEN|SECRET|API_KEY|PASSWORD)\s*[:=]\s*)([^\s,;]+)"), r"\1[REDACTED]"),
)

#: Reads are never denied (debugging needs .env), but reads of likely
#: secret-bearing files are flagged so retention policy can treat them
#: differently. Whole path-segment matching only -- "tokenizer.py" must
#: not match, "secrets.yaml" must.
SENSITIVE_NAMES = frozenset({".env", ".envrc", "credentials.json", ".npmrc", ".pypirc"})
SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
SENSITIVE_SEGMENTS = frozenset({
    "secret", "secrets", "credential", "credentials", "token", "tokens",
    "password", "passwords", "private", "id_rsa", "id_ed25519",
})


def is_sensitive_path(target: str) -> bool:
    lowered = target.replace("\\", "/").lower()
    name = lowered.rsplit("/", 1)[-1]
    if name in SENSITIVE_NAMES or name.startswith(".env."):
        return True
    if name.endswith(SENSITIVE_SUFFIXES):
        return True
    segments = re.split(r"[^a-z0-9_]+", name)
    return any(segment in SENSITIVE_SEGMENTS for segment in segments)


def redact_text(value: object, limit: int = 1000) -> str:
    """Remove common credentials before durable evidence logging."""
    text = str(value)
    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text[:limit]


def redact_value(value: object) -> object:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {str(key): redact_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    return value


def main():
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, TypeError):
        print("{}")
        return

    try:
        enter_workspace(payload)
    except (OSError, ValueError):
        print("{}")
        return

    tool_name, tool_input = tool_call(payload)
    tool_output = payload.get("tool_output", "")
    success = payload.get("success", not bool(payload.get("error")))
    timestamp = datetime.now(timezone.utc).isoformat()
    roots = workspace_roots(antigravity_envelope(payload)[0])

    try:
        session_dir = claim_pending_child(payload) or session_dir_for_payload(payload)
    except LockAcquisitionError as error:
        print(f"Gravitas PostToolUse lock error during claim: {error}", file=sys.stderr)
        session_dir = session_dir_for_payload(payload)
    if conversation_key(payload):
        # PostToolUse is telemetry only. It must not create half-initialized
        # root sessions; SessionStart owns root initialization.
        if not (session_dir and (session_dir / "contract.json").is_file()
                and (session_dir / "state.json").is_file()):
            print("{}")
            return
    elif session_dir is None:
        session_dir = session_dir_for_payload(payload, create=True)
    if session_dir is None:
        print("{}")
        return
    fingerprint = action_fingerprint(tool_name, tool_input)

    # Reconcile child-session state after explicit host termination calls.
    # Only run on successful kill/kill_all; failed calls keep children active,
    # and list output is never trusted to cancel possibly pending children.
    # Do not write a synthetic "write" event into evidence.jsonl so existing
    # parent validator freshness is preserved.
    _kill_failure_re = re.compile(
        r"(?i)\b(?:error:|failed\s+to\s+kill|could\s+not\s+kill|killed\s+0\b|"
        r"no\s+(?:matching|active)\s+subagent|subagent\s+not\s+found)"
    )

    def _kill_output_failed(output: object) -> bool:
        if isinstance(output, dict):
            return output.get("success") is False or bool(output.get("error"))
        if isinstance(output, str):
            return bool(_kill_failure_re.search(output))
        return False

    if tool_name == "manage_subagents" and success is True and not _kill_output_failed(tool_output):
        action = str(tool_input.get("Action") or tool_input.get("action") or "").strip().lower()
        try:
            if action == "kill_all":
                reconcile_terminated_children(
                    session_dir,
                    kill_all=True,
                    reason="terminated via manage_subagents kill_all",
                )
            elif action == "kill":
                raw_ids = next(
                    (
                        tool_input[key]
                        for key in ("ConversationIds", "conversation_ids", "ConversationId", "conversation_id")
                        if key in tool_input
                    ),
                    None,
                )
                ids: list[str] = []
                if isinstance(raw_ids, str):
                    stripped = raw_ids.strip()
                    if stripped.startswith("["):
                        try:
                            parsed = json.loads(stripped)
                        except ValueError:
                            parsed = None
                        if isinstance(parsed, list):
                            ids = [item.strip() for item in parsed if isinstance(item, str) and item.strip()]
                    elif stripped:
                        ids = [stripped]
                elif isinstance(raw_ids, list):
                    ids = [item.strip() for item in raw_ids if isinstance(item, str) and item.strip()]
                if ids:
                    reconcile_terminated_children(
                        session_dir,
                        conversation_ids=ids,
                        reason="terminated via manage_subagents kill",
                    )
        except (LockAcquisitionError, OSError, ValueError) as error:
            print(f"Gravitas PostToolUse child reconciliation error: {error}", file=sys.stderr)

    # Record file reads for read-before-write enforcement. The stored path is
    # canonical (absolute, realpath-resolved) so later compares are stable.
    if tool_name in READ_TOOLS:
        target = target_file(tool_name, tool_input)
        if target:
            canonical_target = canonical_path(target, roots)
            content_hash = file_sha256(canonical_target) if success else None
            record_evidence(session_dir, {
                "source": "read",
                "file": str(canonical_target),
                "timestamp": timestamp,
                "resolution_ids": resolution_links(session_dir, source="read", file=target),
                **({"file_sha256": content_hash} if content_hash else {}),
                **({"sensitive": True} if is_sensitive_path(target) else {}),
            })

    # Record failures for duplicate prevention
    if not success:
        failure_entry = {
            "tool": tool_name,
            "input_summary": redact_value({k: v for k, v in tool_input.items() if k != "CodeContent"}),
            "fingerprint": fingerprint,
            "error": redact_text(tool_output, limit=500),
            "timestamp": timestamp
        }
        append_jsonl(session_dir / "failures.jsonl", failure_entry)

    # Host hook payloads are telemetry only. Official Antigravity PostToolUse
    # documentation does not promise stdout or exit status, so these records
    # must never satisfy the completion gate. ``validator_runner.py`` owns that.
    if tool_name == "run_command":
        command = tool_input.get("CommandLine", tool_input.get("command", ""))
        # A native validator wrapper is exempt from the generic shell post
        # write only when this exact host call matches an anchored pre-intent.
        conv_key = conversation_key(payload)
        call_hash = (
            native_operation_id(conv_key, payload.get("stepIdx"), tool_name, tool_input)
            if conv_key is not None
            else None
        )
        if call_hash and success is True:
            valid, _ = verify_with_anchor(session_dir)
            if valid:
                try:
                    entries = [json.loads(line) for line in (session_dir / "evidence.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
                except (OSError, ValueError):
                    entries = []
                intents = [entry for entry in entries if isinstance(entry, dict)
                           and entry.get("source") == "write" and entry.get("mutation_kind") == "native_validator"
                           and entry.get("mutation_phase") == "intent" and entry.get("native_command_sha256") == call_hash]
                if len(intents) == 1:
                    record_evidence(session_dir, {"source": "write", "file": None,
                                                  "mutation_kind": "native_validator", "mutation_phase": "completion",
                                                  "mutation_id": intents[0].get("mutation_id"),
                                                  "native_command_sha256": call_hash, "success": True,
                                                  "timestamp": timestamp})
                    print("{}")
                    return
        source = next((name for name, terms in {
            "test_run": ["vitest", "pytest", "jest", "go test", "cargo test", "rspec", "dotnet test", "mvn test"],
            "lint": ["eslint", "ruff", "clippy", "rubocop"],
            "type_check": ["tsc", "mypy", "cargo check"],
            "build": ["npm run build", "dotnet build", "mvn package"],
        }.items() if any(term in command for term in terms)), None)
        if source:
            output_snippet = redact_text(tool_output)
            record_evidence(session_dir, {
                "source": source,
                "command": command,
                "success": success,
                "output_snippet": output_snippet,
                "evidence": output_snippet,
                "verdict": "PASS" if success else "FAIL",
                "timestamp": timestamp
            })

        # Record file writes from shell mutations so freshness is invalidated.
        if command:
            classification = classify_shell(command)
            if classification.get("mutation") in ("mutation", "destructive", "write"):
                paths = classification.get("paths", [])
                for path in paths or [None]:
                    recorded = str(canonical_path(path, roots)) if path else None
                    record_evidence(session_dir, {
                        "source": "write",
                        "file": recorded,
                        "command": command,
                        "success": success,
                        "timestamp": timestamp,
                    })

    # Record file writes
    if tool_name in WRITE_TOOLS:
        target = target_file(tool_name, tool_input)
        conv_key = conversation_key(payload)
        operation = (
            native_operation_id(conv_key, payload.get("stepIdx"), tool_name, tool_input)
            if conv_key is not None
            else None
        )
        record_evidence(session_dir, {
            "source": "write",
            "file": str(canonical_path(target, roots)) if target else "",
            "success": success,
            "timestamp": timestamp,
            **({"mutation_phase": "completion", "mutation_kind": "native_file", "mutation_id": operation}
               if operation else {}),
        })

    # Antigravity's PostToolUse contract requires an empty JSON object.
    print("{}")


if __name__ == "__main__":
    ensure_jsonschema_runtime()
    main()
