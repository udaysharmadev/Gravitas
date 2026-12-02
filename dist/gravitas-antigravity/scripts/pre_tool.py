#!/usr/bin/env python3
"""Gravitas PreToolUse hook.

Deterministic enforcement before any tool call. Core policy consumes the
normalized action model (gravitas_action) through the policy engine
(gravitas_policy); this file owns Antigravity I/O and session state only.

Order: fail-closed parsing -> uninitialized-conversation guard ->
pre-execution /grill-me interview gate (when enabled) ->
action lock -> scope guard -> destructive confirm -> read-before-write ->
duplicate-failure guard.

Input (stdin): Antigravity JSON with toolCall.name and toolCall.args
Output (stdout): JSON with decision: allow|deny|force_ask and an optional reason
"""
from __future__ import annotations
import json
import os
import secrets
import shlex
import sys
from pathlib import Path

from gravitas_action import antigravity_envelope, canonical_path, workspace_roots
from child_session import (
    claim_pending_child,
    register_pending_spawns,
    subagent_specs,
    validate_child_authority,
)
from evidence_chain import append_evidence, file_sha256, native_operation_id, resolution_matches, sha256, verified_resolution_records, verify_with_anchor
from gravitas_policy import (
    MODE_ALIASES,
    MODES,
    READ_ONLY_MODES,
    action_fingerprint,
    evaluate_action,
    normalize,
    normalize_mode,
)
from session_context import (
    conversation_key,
    ensure_session_contract,
    enter_workspace,
    session_dir_for_payload,
    strict_uninitialized_enabled,
)


def load_contract(session_dir: Path) -> dict:
    contract_path = session_dir / "contract.json"
    if contract_path.exists():
        with open(contract_path) as f:
            return json.load(f)
    return {}


def load_failures(session_dir: Path) -> list:
    failures_path = session_dir / "failures.jsonl"
    if not failures_path.exists():
        return []
    failures = []
    with open(failures_path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    failures.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return failures


def active_failures(failures: list, resolutions: dict) -> list:
    """Apply resolution markers in order so a later failure re-arms its ban."""
    latest_by_fingerprint = {}
    unkeyed = []
    for entry in failures:
        if not isinstance(entry, dict):
            continue
        fingerprint = entry.get("fingerprint")
        if not fingerprint:
            if not resolution_matches(entry, resolutions.get(entry.get("resolution_id"))):
                unkeyed.append(entry)
            continue
        latest_by_fingerprint[fingerprint] = entry
    return unkeyed + [
        entry for entry in latest_by_fingerprint.values()
        if not resolution_matches(entry, resolutions.get(entry.get("resolution_id")))
    ]


def load_reads(session_dir: Path) -> set:
    """Load reads whose current content still matches the recorded snapshot."""
    recorded_reads = {}
    evidence_path = session_dir / "evidence.jsonl"
    if not evidence_path.exists():
        return set()
    with open(evidence_path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    entry = json.loads(line)
                    if entry.get("source") == "read" and isinstance(entry.get("file"), str):
                        recorded_hash = entry.get("file_sha256")
                        if isinstance(recorded_hash, str):
                            recorded_reads[entry["file"]] = recorded_hash
                except json.JSONDecodeError:
                    pass
    return {
        path for path, recorded_hash in recorded_reads.items()
        if file_sha256(Path(path)) == recorded_hash
    }


def is_minimal_auto_contract(contract: dict) -> bool:
    """Return True for an auto-bootstrapped contract with no explicit criteria/validators."""
    return (
        isinstance(contract, dict)
        and contract.get("auto_bootstrapped") is True
        and not contract.get("acceptance_criteria")
        and not contract.get("required_validators")
        and not contract.get("validators")
    )


def deny(reason: str):
    print(json.dumps({"decision": "deny", "reason": reason}))


def interview_gate_enabled(contract: dict, payload: dict) -> bool:
    """Return True when the pre-execution /grill-me gate is active for this session.

    Backwards-compatible with legacy contracts that omit interview fields:
    enforced whenever the contract opts in (``require_interview: true``),
    explicitly records ``interview_completed: false``, or the environment sets
    ``GRAVITAS_REQUIRE_INTERVIEW=1`` for a native conversation. Delegated child
    sessions (``parent_session`` set) inherit the parent's completed interview.
    """
    if not isinstance(contract, dict) or not contract:
        return False
    if contract.get("parent_session"):
        return False
    if contract.get("require_interview") is True:
        return True
    if contract.get("interview_completed") is False:
        return True
    env_flag = os.environ.get("GRAVITAS_REQUIRE_INTERVIEW", "").strip().lower()
    if env_flag in ("1", "true", "yes") and conversation_key(payload):
        return True
    return False


def interview_gate_reason(contract: dict, payload: dict, action) -> str | None:
    """Return a denial reason if an uninterviewed session attempts mutation/exec."""
    if action.kind not in ("write", "execute", "network"):
        return None
    if not interview_gate_enabled(contract, payload):
        return None
    if contract.get("interview_completed") is True:
        return None
    return (
        "Pre-execution /grill-me interview not completed; ask all relevant questions "
        "and initialize with --interviewed (or set interview_completed: true) "
        "before mutating or executing."
    )


def native_validator_request(command: object) -> dict | None:
    """Parse the explicit native-validator form; never execute shell syntax."""
    if not isinstance(command, str):
        return None
    try:
        args = shlex.split(command)
    except ValueError:
        if "--native" in command:
            raise ValueError("invalid native validator command")
        return None
    if args[:3] != ["gravitas", "validator", "--native"]:
        return None
    args = args[3:]
    if "--" not in args:
        raise ValueError("native validator requires -- before the command")
    boundary = args.index("--")
    options, actual = args[:boundary], args[boundary + 1:]
    values = {"--criterion-id": []}
    if not actual or len(options) % 2:
        raise ValueError("invalid native validator arguments")
    for index in range(0, len(options), 2):
        flag, value = options[index:index + 2]
        if flag == "--criterion-id":
            values[flag].append(value)
        elif flag in ("--session-dir", "--validator-id") and flag not in values:
            values[flag] = value
        else:
            raise ValueError("invalid or duplicate native validator option")
    if "--session-dir" not in values or "--validator-id" not in values:
        raise ValueError("native validator requires a session and validator ID")
    return {"session": values["--session-dir"], "validator": values["--validator-id"],
            "criteria": values["--criterion-id"], "command": actual}


def main():
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, TypeError):
        deny("Gravitas could not parse the PreToolUse payload; denied fail-closed.")
        return

    try:
        enter_workspace(payload)
    except (OSError, ValueError):
        deny("Gravitas could not resolve the hook workspace; denied fail-closed.")
        return

    envelope, action = antigravity_envelope(payload)
    if envelope is None or action is None:
        deny("Gravitas received a PreToolUse payload without toolCall.name.")
        return

    session_dir = session_dir_for_payload(payload)
    # A subagent's first hook can arrive before its SessionStart handler has
    # created a contract. Claim the pending spawn here so the child is never
    # denied merely because initialization raced the first tool call.
    if session_dir is None or not (session_dir / "contract.json").exists():
        claimed = claim_pending_child(payload)
        if claimed is not None:
            session_dir = claimed

    has_contract = bool(session_dir and (session_dir / "contract.json").exists())
    if conversation_key(payload) and not has_contract:
        if strict_uninitialized_enabled():
            if action.kind in ("write", "execute", "network"):
                deny("Native session is not initialized with a Gravitas contract; mutations and shell commands fail closed.")
                return
        else:
            bootstrapped = ensure_session_contract(payload)
            if bootstrapped is not None:
                session_dir = bootstrapped
                has_contract = bool(session_dir and (session_dir / "contract.json").exists())

    if session_dir and (session_dir / "contract.json").exists():
        try:
            contract = load_contract(session_dir)
        except (OSError, json.JSONDecodeError):
            deny("Gravitas contract is corrupt or unreadable; denied fail-closed.")
            return
        if not isinstance(contract, dict):
            deny("Gravitas contract must be a JSON object; denied fail-closed.")
            return
    else:
        contract = {}

    raw_mode = contract.get("mode", "implement")
    if raw_mode not in MODES and raw_mode not in MODE_ALIASES:
        deny(f"Unknown contract mode {raw_mode!r}; denied fail-closed.")
        return
    mode = normalize_mode(raw_mode)

    if (has_contract and (action.kind in ("write", "execute", "network")
                          or action.tool == "invoke_subagent")):
        try:
            validate_child_authority(session_dir, contract)
        except (OSError, ValueError):
            deny("Child delegation authority is missing, changed, or exceeds its current parent; denied fail-closed.")
            return

    # Register delegated children before the host creates their conversations.
    # The marker is injected into each subagent prompt so SessionStart (or the
    # first-hook fallback) can claim the matching pending contract. Spawning is
    # still allowed when registration is impossible: Antigravity ignores a
    # PreToolUse block for invoke_subagent, so denying here would only hide the
    # missing contract instead of preventing the spawn.
    overwrite = None
    if action.tool == "invoke_subagent" and has_contract:
        specs = subagent_specs(envelope.args)
        if specs:
            try:
                _, modified = register_pending_spawns(session_dir, contract, specs)
            except (OSError, ValueError):
                modified = []
            if modified:
                original = envelope.args.get("Subagents", envelope.args.get("subagents"))
                overwrite = {
                    "Subagents": json.dumps(modified) if isinstance(original, str) else modified
                }

    interview_denial = interview_gate_reason(contract, payload, action)
    if interview_denial:
        deny(interview_denial)
        return

    if action.kind == "write" and not session_dir:
        target = action.paths[0] if action.paths else ""
        if target and canonical_path(target, workspace_roots(envelope)).exists():
            deny("Read-before-write violation: no Gravitas session has recorded a read of this existing file.")
            return

    failures = load_failures(session_dir) if session_dir else []
    reads = load_reads(session_dir) if session_dir else set()
    fingerprint = action_fingerprint(envelope.tool, envelope.args)

    # A resolution re-arms exactly the latest failure for that fingerprint.
    resolutions = {}
    if session_dir and any(
        isinstance(entry, dict) and entry.get("resolved") is True
        for entry in failures
    ):
        resolutions = verified_resolution_records(session_dir)
    failed = {entry.get("fingerprint") for entry in active_failures(failures, resolutions)
              if entry.get("fingerprint")}

    decision, reason = evaluate_action(
        action,
        mode=mode,
        allowed_scope=contract.get("allowed_write_scope", []),
        forbidden_scope=contract.get("forbidden_scope", []),
        reads=reads,
        failed_fingerprints=failed,
        roots=workspace_roots(envelope),
        fingerprint=fingerprint,
    )
    native_request = None
    native_intent = None
    if decision == "allow" and envelope.tool == "run_command" and conversation_key(payload):
        try:
            native_request = native_validator_request(envelope.args.get("CommandLine"))
            if native_request is not None:
                from validator_runner import validate_invocation
                if not session_dir or Path(native_request["session"]).resolve() != session_dir.resolve():
                    raise ValueError("native validator must use the current session")
                raw_cwd = envelope.args.get("Cwd", str(Path.cwd()))
                if not isinstance(raw_cwd, str) or Path(raw_cwd).resolve() != Path.cwd().resolve():
                    raise ValueError("native validator must run from the workspace root")
                if type(payload.get("stepIdx")) is not int or payload["stepIdx"] < 0:
                    raise ValueError("native validator needs a valid step index")
                if envelope.args.get("RunPersistent") is True:
                    raise ValueError("native validators must run in the foreground")
                validate_invocation(contract, native_request["validator"], native_request["criteria"], native_request["command"])
                inner_args = {"CommandLine": shlex.join(native_request["command"])}
                inner = normalize("run_command", inner_args)
                inner_decision, inner_reason = evaluate_action(
                    inner, mode=mode, allowed_scope=contract.get("allowed_write_scope", []),
                    forbidden_scope=contract.get("forbidden_scope", []),
                    reads=reads, failed_fingerprints=failed, roots=workspace_roots(envelope),
                    fingerprint=action_fingerprint("run_command", inner_args),
                )
                if inner_decision != "allow":
                    raise ValueError("validator command is not allowed without further approval: " + inner_reason)
                token = secrets.token_hex(32)
                launch = [sys.executable, str(Path(__file__).with_name("validator_runner.py").resolve()),
                          "--session-dir", str(session_dir.resolve()), "--validator-id", native_request["validator"],
                          "--native-operation-id", token]
                for criterion in native_request["criteria"]:
                    launch.extend(["--criterion-id", criterion])
                # A validator's own timeout is 300 seconds. Keep the host
                # call synchronous long enough for its owned result to be
                # appended before PostToolUse fires.
                wait_ms = envelope.args.get("WaitMsBeforeAsync", 0)
                if type(wait_ms) is not int or wait_ms < 0:
                    raise ValueError("native validator has an invalid asynchronous wait")
                wait_ms = max(wait_ms, 310_000)
                launch.extend(["--", *native_request["command"]])
                rewritten = shlex.join(launch)
                rewritten_args = {**envelope.args, "CommandLine": rewritten,
                                  "WaitMsBeforeAsync": wait_ms, "RunPersistent": False}
                native_intent = {"mutation_kind": "native_validator", "mutation_id": token,
                                 "native_command_sha256": native_operation_id(conversation_key(payload), payload["stepIdx"], envelope.tool, rewritten_args),
                                 "native_validator_command_sha256": sha256(native_request["command"]),
                                 "contract_sha256": sha256(contract),
                                 "validator_id": native_request["validator"],
                                 "criterion_ids": native_request["criteria"]}
                overwrite = {"CommandLine": rewritten, "WaitMsBeforeAsync": wait_ms,
                             "RunPersistent": False}
        except (OSError, ValueError) as error:
            deny(f"Native validator denied: {error}")
            return
    if (decision in ("allow", "force_ask") and session_dir
            and (action.kind == "write" or action.mutation != "none")):
        # Intent is conservative: it invalidates prior evidence even if a
        # later hook or user approval prevents execution. It closes the gap
        # where a completed mutation has no PostToolUse event.
        try:
            intent = {"source": "write", "file": None, "mutation_phase": "intent"}
            if native_intent is not None:
                intent.update(native_intent)
            elif conversation_key(payload) and (action.kind == "write" or envelope.tool == "run_command"):
                operation = native_operation_id(conversation_key(payload), payload.get("stepIdx"), envelope.tool, envelope.args)
                if operation is None:
                    if not is_minimal_auto_contract(contract):
                        deny("Gravitas cannot correlate this native mutation without a valid step index; denied fail-closed.")
                        return
                else:
                    kind = "native_file" if action.kind == "write" else "native_shell"
                    intent.update({"mutation_kind": kind, "mutation_id": operation})
            append_evidence(session_dir, intent)
            valid, _ = verify_with_anchor(session_dir)
        except (OSError, ValueError):
            valid = False
        if not valid:
            deny("Gravitas could not anchor mutation intent; denied fail-closed.")
            return
    if decision == "allow":
        result = {"decision": "allow"}
        if overwrite:
            result["overwrite"] = overwrite
        print(json.dumps(result))
    elif decision == "force_ask":
        print(json.dumps({"decision": "force_ask", "reason": reason}))
    else:
        deny(reason)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # The host ignores nonzero hook exits; always return a denial on an
        # unexpected internal error instead of silently losing enforcement.
        print(f"Gravitas PreToolUse internal error: {type(error).__name__}", file=sys.stderr)
        deny("Gravitas PreToolUse encountered an internal error; denied fail-closed.")
