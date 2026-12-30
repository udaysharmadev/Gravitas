#!/usr/bin/env python3
"""Gravitas PreToolUse hook.

Deterministic enforcement before any tool call. Core policy consumes the
normalized action model (gravitas_action) through the policy engine
(gravitas_policy); this file owns Antigravity I/O and session state only.

Order: fail-closed parsing -> uninitialized-conversation guard ->
action lock -> scope guard -> destructive confirm -> read-before-write ->
duplicate-failure guard.

Input (stdin): Antigravity JSON with toolCall.name and toolCall.args
Output (stdout): JSON with decision: allow|deny|force_ask and an optional reason
"""
from __future__ import annotations
import json
import os
import re
import secrets
import shlex
import sys
from pathlib import Path
from hook_runtime import ensure_jsonschema_runtime

from gravitas_action import antigravity_envelope, canonical_path, workspace_roots
from child_session import (
    claim_pending_child,
    has_child_marker,
    register_pending_spawns,
    subagent_specs,
    validate_child_authority,
)
from evidence_chain import (
    LockAcquisitionError,
    active_failures,
    append_evidence,
    anchor_path,
    file_sha256,
    load_failures,
    native_operation_id,
    sha256,
    verified_resolution_records,
    verify_with_anchor,
)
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
    SESSION_ROOT,
    conversation_key,
    enter_workspace,
    session_dir_for_payload,
)
from session_start import bootstrap_root_session


def load_contract(session_dir: Path) -> dict:
    contract_path = session_dir / "contract.json"
    if contract_path.exists():
        with open(contract_path, encoding="utf-8") as f:
            loaded = json.load(f)
        if not isinstance(loaded, dict):
            raise ValueError("contract.json must contain a JSON object")
        return loaded
    return {}


def load_reads(session_dir: Path) -> set:
    """Load reads whose current content still matches the recorded snapshot."""
    recorded_reads = {}
    evidence_path = session_dir / "evidence.jsonl"
    if not evidence_path.exists():
        return set()
    with open(evidence_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    entry = json.loads(line)
                    if isinstance(entry, dict) and entry.get("source") == "read" and isinstance(entry.get("file"), str):
                        recorded_hash = entry.get("file_sha256")
                        if isinstance(recorded_hash, str):
                            recorded_reads[entry["file"]] = recorded_hash
                except json.JSONDecodeError:
                    pass
    return {
        path for path, recorded_hash in recorded_reads.items()
        if file_sha256(Path(path)) == recorded_hash
    }


def deny(reason: str):
    print(json.dumps({"decision": "deny", "reason": reason}))


def _ps5_native_arg(value: str) -> str:
    """Quote one argv item for Windows PowerShell 5.1 native command calls."""
    if value == "":
        return "'\"\"'"
    escaped = re.sub(r'(\\*)"', lambda match: match.group(1) * 2 + r'\"', value)
    if any(character.isspace() for character in escaped):
        escaped = re.sub(r'(\\*)$', lambda match: match.group(1) * 2, escaped)
    return "'" + escaped.replace("'", "''") + "'"


def _format_native_validator_command(launch: list[str]) -> str:
    if os.name == "nt":
        return "& " + " ".join(_ps5_native_arg(part) for part in launch)
    return shlex.join(launch)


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
    criteria: list[str] = []
    values: dict[str, str] = {}
    if not actual or len(options) % 2:
        raise ValueError("invalid native validator arguments")
    for index in range(0, len(options), 2):
        flag, value = options[index:index + 2]
        if flag == "--criterion-id":
            criteria.append(value)
        elif flag in ("--session-dir", "--validator-id") and flag not in values:
            values[flag] = value
        else:
            raise ValueError("invalid or duplicate native validator option")
    if "--session-dir" not in values or "--validator-id" not in values:
        raise ValueError("native validator requires a session and validator ID")
    return {"session": values["--session-dir"], "validator": values["--validator-id"],
            "criteria": criteria, "command": actual}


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
    contract_error: str | None = None
    try:
        contract = load_contract(session_dir) if session_dir else {}
    except (OSError, ValueError) as error:
        contract = {}
        contract_error = str(error)
    # A subagent's first hook can arrive before its SessionStart handler has
    # claimed the pending spawn, OR SessionStart may have raced ahead of
    # lastUserInput/transcript and written a provisional bootstrap contract.
    # Claim the pending spawn here so the child receives its restricted
    # contract and binds to the parent before its first tool call.
    if (session_dir is None
            or not (session_dir / "contract.json").exists()
            or (contract.get("provisional") is True and not contract.get("parent_session"))):
        try:
            claimed = claim_pending_child(payload)
        except LockAcquisitionError as error:
            deny(
                f"Delegated child claim blocked: could not acquire session state lock ({error}). "
                "Refusing to bootstrap a standalone provisional session; retry once lock contention clears."
            )
            return
        if claimed is not None:
            session_dir = claimed
        elif (
            (session_dir is None or not (session_dir / "contract.json").exists())
            and conversation_key(payload)
            and not has_child_marker(payload)
        ):
            # Derive the expected path without creating a directory when the
            # session was removed, so a user-local anchor remains visible.
            anchor_session_dir = session_dir or SESSION_ROOT / conversation_key(payload)
            has_prior_anchor = anchor_path(anchor_session_dir).exists()
            if has_prior_anchor:
                # A surviving user-local anchor proves this conversation key
                # had a prior lifecycle. PreToolUse cannot rotate it or
                # recreate a missing contract; only a new SessionStart may.
                if action.kind != "read":
                    deny("Gravitas found a prior session anchor without its workspace contract; mutation denied fail-closed.")
                    return
            elif os.environ.get("GRAVITAS_STRICT_UNINITIALIZED") != "1":
                # A conversation that started before Gravitas was installed/enabled
                # never received a SessionStart hook. Bootstrap a workspace-bounded
                # provisional contract on demand instead of forcing a new session.
                try:
                    bootstrap_root_session(payload)
                    session_dir = session_dir_for_payload(payload)
                except (OSError, ValueError):
                    pass
    if contract_error is None:
        try:
            contract = load_contract(session_dir) if session_dir else {}
        except (OSError, ValueError) as error:
            contract = {}
            contract_error = str(error)
    if contract_error is not None:
        deny(f"Contract is corrupt or unreadable ({contract_error}); denied fail-closed.")
        return
    raw_mode = contract.get("mode", "implement")
    if raw_mode not in MODES and raw_mode not in MODE_ALIASES:
        deny(f"Unknown contract mode {raw_mode!r}; denied fail-closed.")
        return
    mode = normalize_mode(raw_mode)

    if action.tool == "invoke_subagent":
        scripts_init = Path(__file__).with_name("init_session.py").resolve()
        abs_session = session_dir.resolve() if session_dir else None
        workspace_ref = str(Path.cwd().resolve())
        session_ref = str(abs_session) if abs_session else "<session-dir>"
        create_flag = " --create" if not abs_session else ""
        formalize_help = (
            f"Run `gravitas formalize --workspace \"{workspace_ref}\" --session-dir \"{session_ref}\"{create_flag} --contract <file>` "
            f"(or if `gravitas` is not on PATH: `python \"{scripts_init}\" --formalize --workspace \"{workspace_ref}\" --session-dir \"{session_ref}\"{create_flag} --contract <file>`). "
            "Prefer `--contract <file>` over inline `--contract-json` on Windows PowerShell 5.1. "
            "Do not silently substitute inline self-review for required independent review."
        )
        if not session_dir or not (session_dir / "contract.json").is_file():
            deny("Session is uninitialized (missing contract.json); delegation denied fail-closed. " + formalize_help)
            return
        if "provisional" in contract and type(contract["provisional"]) is not bool:
            deny("Contract has invalid provisional flag; delegation denied fail-closed.")
            return
        if "advisory" in contract and type(contract["advisory"]) is not bool:
            deny("Contract has invalid advisory flag; delegation denied fail-closed.")
            return
        if contract.get("provisional") is True:
            deny(
                "Delegation is disabled for a provisional root session; create a formal task contract first. "
                + formalize_help
            )
            return
        if "delegation_policy" in contract:
            delegation_policy = contract["delegation_policy"]
            if (
                not isinstance(delegation_policy, str)
                or delegation_policy not in ("forbidden", "allowed", "required")
            ):
                deny(f"Invalid delegation_policy {delegation_policy!r}; delegation denied fail-closed.")
                return
            if delegation_policy == "forbidden":
                deny("Delegation is disallowed by contract delegation_policy='forbidden'.")
                return
        if not contract.get("parent_session"):
            criteria = contract.get("acceptance_criteria")
            if not isinstance(criteria, list) or (not criteria and contract.get("advisory") is not True):
                deny(
                    "Delegation requires a formal task contract with acceptance_criteria. "
                    + formalize_help
                )
                return

    if (session_dir and (session_dir / "contract.json").is_file()
            and (action.kind in ("write", "execute", "network") or action.tool == "invoke_subagent")):
        try:
            validate_child_authority(session_dir, contract)
        except LockAcquisitionError as error:
            deny(
                f"Child delegation authority check blocked by session state lock ({error}); "
                "retry once lock contention clears."
            )
            return
        except (OSError, ValueError):
            deny("Child delegation authority is missing, changed, or exceeds its current parent; denied fail-closed.")
            return

    # Register delegated children before the host creates their conversations.
    # The marker is injected into each subagent prompt so SessionStart (or the
    # first-hook fallback) can claim the matching pending contract. Registration
    # failures fail closed instead of allowing an unregistered child to spawn
    # and bootstrap as a standalone provisional session.
    overwrite = None
    if action.tool == "invoke_subagent" and session_dir:
        specs = subagent_specs(envelope.args)
        if specs:
            try:
                _, modified = register_pending_spawns(session_dir, contract, specs)
            except LockAcquisitionError as error:
                deny(
                    f"Delegation registration failed: could not acquire parent session state lock ({error}). "
                    "Retry once lock contention clears; refusing to spawn an unregistered child session."
                )
                return
            except (OSError, ValueError) as error:
                deny(
                    f"Delegation registration failed ({type(error).__name__}: {error}); "
                    "refusing to spawn an unregistered child session."
                )
                return
            if not modified:
                deny(
                    "Delegation registration produced no child contracts; "
                    "refusing to spawn an unregistered child session."
                )
                return
            if modified:
                if "Subagents" in envelope.args or "subagents" in envelope.args:
                    key = "Subagents" if "Subagents" in envelope.args else "subagents"
                    original = envelope.args[key]
                    overwrite = {
                        key: json.dumps(modified) if isinstance(original, str) else modified
                    }
                elif len(modified) == 1 and isinstance(
                    modified[0].get("Prompt", modified[0].get("prompt")), str
                ):
                    prompt_key = "Prompt" if "Prompt" in envelope.args or "prompt" not in envelope.args else "prompt"
                    overwrite = {prompt_key: modified[0].get("Prompt", modified[0].get("prompt", ""))}

    # A native conversation without an initialized contract is deliberately
    # unable to mutate. This prevents one task from inheriting another task's
    # policy via a "latest session" fallback.
    if conversation_key(payload) and not (session_dir and (session_dir / "contract.json").is_file()):
        if (action.kind in ("write", "network")
                or (action.kind == "execute" and action.mutation != "none")
                or action.tool == "invoke_subagent"):
            deny("Native session has no contract; only read-only inspection is allowed until SessionStart initializes it.")
            return

    if action.kind == "write" and not session_dir:
        target = action.paths[0] if action.paths else ""
        if target and canonical_path(target, workspace_roots(envelope)).exists():
            deny("Read-before-write violation: no Gravitas session has recorded a read of this existing file.")
            return

    failures = load_failures(session_dir) if session_dir else []
    mutating = (action.kind in ("write", "network")
                or (action.kind == "execute" and action.mutation != "none"))
    if mutating and any(entry.get("_ledger_corrupt") for entry in failures):
        deny("Gravitas failure ledger contains invalid UTF-8; mutation denied fail-closed.")
        return
    if mutating and session_dir and (session_dir / "evidence.jsonl").exists():
        valid, reason = verify_with_anchor(session_dir)
        if not valid:
            deny(f"Gravitas evidence ledger is invalid; mutation denied fail-closed ({reason}).")
            return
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
    conv_key = conversation_key(payload)
    if decision == "allow" and envelope.tool == "run_command" and conv_key:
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
                rewritten = _format_native_validator_command(launch)
                rewritten_args = {**envelope.args, "CommandLine": rewritten,
                                  "WaitMsBeforeAsync": wait_ms, "RunPersistent": False}
                native_intent = {"mutation_kind": "native_validator", "mutation_id": token,
                                 "native_command_sha256": native_operation_id(conv_key, payload["stepIdx"], envelope.tool, rewritten_args),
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
        anchor_error = None
        verify_reason = ""
        try:
            intent = {"source": "write", "file": None, "mutation_phase": "intent"}
            if native_intent is not None:
                intent.update(native_intent)
            elif conv_key and (action.kind == "write" or envelope.tool == "run_command"):
                operation = native_operation_id(conv_key, payload.get("stepIdx"), envelope.tool, envelope.args)
                if operation is None:
                    deny("Gravitas cannot correlate this native mutation without a valid step index; denied fail-closed.")
                    return
                kind = "native_file" if action.kind == "write" else "native_shell"
                intent.update({"mutation_kind": kind, "mutation_id": operation})
            append_evidence(session_dir, intent)
            valid, verify_reason = verify_with_anchor(session_dir)
        except (OSError, ValueError) as error:
            valid = False
            anchor_error = error
        if not valid:
            if isinstance(anchor_error, ValueError) and "jsonschema" in str(anchor_error):
                deny("Gravitas hooks require the 'jsonschema' Python package to anchor mutation intent; install jsonschema or make a Python with it available on PATH.")
            else:
                detail = f"{type(anchor_error).__name__}: {anchor_error}" if anchor_error else verify_reason
                deny(f"Gravitas could not anchor mutation intent ({detail}); denied fail-closed.")
            return
    if decision == "allow":
        result: dict[str, object] = {"decision": "allow"}
        if overwrite:
            result["overwrite"] = overwrite
        print(json.dumps(result))
    elif decision == "force_ask":
        print(json.dumps({"decision": "force_ask", "reason": reason}))
    else:
        deny(reason)


if __name__ == "__main__":
    ensure_jsonschema_runtime()
    try:
        main()
    except Exception as error:
        # The host ignores nonzero hook exits; always return a denial on an
        # unexpected internal error instead of silently losing enforcement.
        print(f"Gravitas PreToolUse internal error: {type(error).__name__}", file=sys.stderr)
        deny("Gravitas PreToolUse encountered an internal error; denied fail-closed.")
