#!/usr/bin/env python3
"""Gravitas Stop hook -- Completion gate.

Before allowing the agent to stop, verifies:
1. All acceptance criteria have evidence in the ledger
2. Required validators were observed to run
3. No known failures are unresolved
4. Circuit breaker: prevents infinite loops

Input (stdin): JSON with agent_response, session_state
Output (stdout): JSON with decision: allow|continue and optional reason
"""
from __future__ import annotations
import json
import shlex
import sys
from pathlib import Path
from hook_runtime import ensure_jsonschema_runtime
from datetime import datetime, timezone
from session_context import conversation_key, enter_workspace, session_dir_for_payload
from child_session import (
    _safe_child_dir,
    child_registration_status,
    claim_pending_child,
    complete_child_handoff,
    expire_children,
    incomplete_children,
    validate_child_authority,
)
from process_runtime import reconcile_jobs
from evidence_chain import (
    LockAcquisitionError,
    active_failures,
    append_evidence,
    load_failures,
    read_text_retry,
    resolution_matches,
    resolution_records,
    verify_with_anchor,
)
from gravitas_evidence import (
    criterion_states,
    declared_validator_pass,
    evidence_deficit,
    is_fresh,
    latest_validator_results,
    matches_contract,
    native_mutation_events_unreconciled,
    native_mutations_settled,
    opencode_completion_writes,
    owned_validator_pass,
)

#: Stop-gate attempt budget: after this many continue cycles the gate must
#: terminate safely instead of looping forever. Termination is explicit
#: unverified (decision allow + UNVERIFIED reason and allow-unverified log), never a false PASS.


def legacy_requirement_met(requirement: object, entry: dict) -> bool:
    """Exact match of a legacy ``required_validators`` item against one evidence entry.

    A requirement is met only by the entry's validator id or by the whole recorded
    command line. A substring test would let ``"test"`` be satisfied by
    ``echo latest``.
    """
    if not isinstance(requirement, str) or not requirement:
        return False
    if entry.get("validator_id") == requirement:
        return True
    command = entry.get("command")
    if not isinstance(command, list) or not all(isinstance(part, str) for part in command):
        return False
    return requirement == shlex.join(command)


def load_contract(session_dir: Path) -> dict | None:
    contract_path = session_dir / "contract.json"
    if not contract_path.exists():
        return None
    try:
        with open(contract_path, encoding="utf-8") as f:
            contract = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    return contract if isinstance(contract, dict) else None


def load_evidence(session_dir: Path) -> list:
    evidence_path = session_dir / "evidence.jsonl"
    if not evidence_path.exists():
        return []
    evidence = []
    # Decode legacy Windows bytes for diagnostics; verify_with_anchor below
    # still reads strictly and blocks completion when the ledger is corrupt.
    with open(evidence_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    evidence.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return evidence


def load_state(session_dir: Path) -> dict:
    state_path = session_dir / "state.json"
    if state_path.exists():
        return json.loads(read_text_retry(state_path, encoding="utf-8"))
    return {}


def count_stop_gate_cycles(session_dir: Path) -> int:
    """Count consecutive continues in the current stop-gate attempt.

    The breaker bounds one attempt, not the whole session. This hook also
    records ``allow`` for successful completions, so counting every line made
    three prior completions exhaust the breaker and auto-allow the next
    attempt unverified, before any evidence was checked. Only a trailing run
    of ``continue`` decisions means the current attempt is looping.
    """
    gate_log = session_dir / "stop_gate.log"
    if not gate_log.exists():
        return 0
    cycles = 0
    with open(gate_log, encoding="utf-8") as f:
        lines = f.read().splitlines()
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            break
        if not isinstance(entry, dict) or entry.get("decision") != "continue":
            break
        cycles += 1
    return cycles


def record_stop_gate_cycle(session_dir: Path, decision: str, reason: str):
    gate_log = session_dir / "stop_gate.log"
    with open(gate_log, "a", encoding="utf-8") as f:
        f.write(json.dumps({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "decision": decision,
            "reason": reason
        }) + "\n")


def criterion_id(criterion: object, index: int) -> str:
    if isinstance(criterion, dict):
        value = criterion.get("id")
        if isinstance(value, str) and value:
            return value
    return f"AC{index}"


def criterion_label(criterion: object, index: int) -> str:
    return criterion.get("statement", criterion.get("id", "")) if isinstance(criterion, dict) else str(criterion)


def resolution_deficits(failures: list, evidence: list, contract: dict, snapshot_cache: dict | None = None) -> list[str]:
    """Require each resolved failure's declared re-read and validation evidence."""
    from gravitas_evidence import parse_time
    import os

    validators = {
        validator.get("id"): validator
        for validator in contract.get("validators", [])
        if isinstance(validator, dict) and isinstance(validator.get("id"), str)
    }
    deficits = []
    ledger_resolutions = resolution_records(evidence)
    failure_resolution_ids = {
        marker.get("resolution_id")
        for marker in failures
        if isinstance(marker, dict)
        and marker.get("resolved") is True
        and isinstance(marker.get("resolution_id"), str)
    }
    for identifier in ledger_resolutions.keys() - failure_resolution_ids:
        deficits.append(f"{identifier}: anchored resolution is missing its failure-log marker")

    latest_by_fingerprint = {}
    unkeyed = []
    for marker in failures:
        if not isinstance(marker, dict):
            continue
        fingerprint = marker.get("fingerprint")
        if isinstance(fingerprint, str) and fingerprint:
            latest_by_fingerprint[fingerprint] = marker
        else:
            unkeyed.append(marker)

    for marker in [*latest_by_fingerprint.values(), *unkeyed]:
        if marker.get("resolved") is not True:
            continue
        resolved_at = parse_time(marker.get("timestamp"))
        resolution_id = marker.get("resolution_id", marker.get("fingerprint", "unknown"))
        anchored = ledger_resolutions.get(resolution_id)
        if not resolution_matches(marker, anchored):
            deficits.append(f"{resolution_id}: resolution metadata is not anchored")
            continue
        if resolved_at is None:
            deficits.append(f"{resolution_id}: resolution timestamp is invalid")
            continue

        required_reads = marker.get("required_reads")
        if not isinstance(required_reads, list) or not required_reads:
            required_reads = ["*"]
        later_reads = []
        for entry in evidence:
            if not isinstance(entry, dict):
                continue
            if entry.get("source") != "read":
                continue
            if resolution_id not in entry.get("resolution_ids", []):
                continue
            read_at = parse_time(entry.get("timestamp"))
            if read_at is None or read_at <= resolved_at:
                continue
            recorded_file = entry.get("file")
            if not isinstance(recorded_file, str) or not recorded_file:
                continue
            later_reads.append((recorded_file, entry))

        missing_reads = []
        for target in required_reads:
            if target == "*" and later_reads:
                continue
            if target != "*":
                target_path = os.path.normcase(os.path.abspath(target))
                if any(os.path.normcase(os.path.abspath(recorded)) == target_path
                       for recorded, _ in later_reads):
                    continue
            missing_reads.append(target)

        required_criteria = marker.get("criterion_ids", [])
        missing_criteria = []
        if not isinstance(required_criteria, list):
            missing_criteria = ["invalid criterion list"]
        else:
            for criterion_id in required_criteria:
                candidates = [
                    entry for entry in evidence
                    if isinstance(entry, dict)
                    and entry.get("source") == "validator"
                    and resolution_id in entry.get("resolution_ids", [])
                    and criterion_id in (entry.get("criterion_ids", []) or [])
                    and entry.get("verdict") == "PASS"
                    and entry.get("exit_code") == 0
                    and isinstance(entry.get("event_hash"), str)
                    and isinstance(entry.get("validator_id"), str)
                    and parse_time(entry.get("timestamp")) is not None
                ]
                candidates = [
                    entry for entry in candidates
                    if (entry_time := parse_time(entry.get("timestamp"))) is not None
                    and entry_time > resolved_at
                    and is_fresh(entry, evidence, snapshot_cache)
                    and owned_validator_pass(entry)
                    and matches_contract(entry, contract)
                    and (
                        not validators
                        or (
                            entry.get("validator_id") in validators
                            and declared_validator_pass(
                                entry, validators[entry["validator_id"]]
                            )
                        )
                    )
                ]
                if not candidates:
                    missing_criteria.append(criterion_id)

        if missing_reads or missing_criteria:
            details = []
            if missing_reads:
                details.append("re-read " + ", ".join(missing_reads))
            if missing_criteria:
                details.append("fresh validator PASS for " + ", ".join(missing_criteria))
            deficits.append(f"{resolution_id}: " + " and ".join(details))
    return deficits


def handoff_child(session_dir: Path, contract: dict) -> tuple[str, str] | None:
    """Complete a child's handoff to its parent, if this is a child session."""
    parent_session = contract.get("parent_session")
    if not isinstance(parent_session, str) or not parent_session:
        return None
    parent_dir = session_dir.parent / parent_session
    if not parent_dir.is_dir():
        return (
            "unverified",
            f"UNVERIFIED: parent session {parent_session!r} not found; child work cannot be credited",
        )
    try:
        reg_status = child_registration_status(session_dir, contract)
    except LockAcquisitionError as error:
        return ("continue", f"child handoff blocked by parent state lock: {error}")
    if reg_status in ("cancelled", "timed_out"):
        return (
            "unverified",
            f"child delegation was {reg_status} by parent; stopping as UNVERIFIED without crediting parent",
        )
    try:
        complete_child_handoff(parent_dir, session_dir)
    except LockAcquisitionError as error:
        return ("continue", f"child handoff blocked by parent state lock: {error}")
    except ValueError as error:
        return ("continue", f"child handoff not ready: {error}")
    except OSError as error:
        return ("continue", f"child handoff failed due to I/O error: {error}")
    return None


def main():
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        # Unparseable payload: cannot verify anything, so do not allow stop
        # as verified completion.
        print(json.dumps({"decision": "continue",
                          "reason": "Completion gate: hook payload unparseable; cannot verify completion"}))
        return

    try:
        enter_workspace(payload)
    except (OSError, ValueError):
        print(json.dumps({"decision": "continue",
                          "reason": "Completion gate: hook workspace unavailable; cannot verify completion"}))
        return

    try:
        session_dir = claim_pending_child(payload) or session_dir_for_payload(payload)
    except LockAcquisitionError as error:
        session_dir = session_dir_for_payload(payload)
        reason = (
            f"Completion gate: could not acquire session state lock while claiming pending child ({error}); "
            "retry once lock contention clears."
        )
        if session_dir and session_dir.is_dir():
            record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return

    # Legacy hooks can run before Gravitas is initialized. A named native
    # conversation, however, must not silently fall back to verified stop.
    if not session_dir:
        if conversation_key(payload):
            print(json.dumps({"decision": "allow", "reason":
                              "Completion gate: native session was never initialized; stopping as UNVERIFIED with no completion claim"}))
        else:
            print(json.dumps({"decision": "allow"}))
        return

    if conversation_key(payload) and not (session_dir / "contract.json").is_file():
        reason = "Completion gate: native session has no contract; stopping as UNVERIFIED with no completion claim"
        record_stop_gate_cycle(session_dir, "allow-unverified", reason)
        print(json.dumps({"decision": "allow", "reason": reason}))
        return

    if conversation_key(payload) and not (session_dir / "state.json").is_file():
        reason = "Completion gate: native session state is missing; cannot verify completion"
        record_stop_gate_cycle(session_dir, "continue", reason)
        if count_stop_gate_cycles(session_dir) >= 3:
            reason = "Completion gate circuit breaker: session state is missing; terminating as UNVERIFIED, not as completion"
            record_stop_gate_cycle(session_dir, "allow-unverified", reason)
            print(json.dumps({"decision": "allow", "reason": reason}))
            return
        print(json.dumps({"decision": "continue", "reason": reason}))
        return

    try:
        expire_children(session_dir)
    except LockAcquisitionError as error:
        reason = (
            f"Completion gate: could not acquire session state lock while expiring children ({error}); "
            "session state was not judged invalid. Retry once lock contention clears."
        )
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return
    except (OSError, ValueError):
        reason = "Completion gate: child session state is invalid; cannot verify completion."
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return

    # Explicit host work and registered children stay blocking even after the
    # ordinary verification circuit breaker threshold. Their deadlines or
    # handoffs release the parent; an unverified stop must not abandon them.
    if "fullyIdle" in payload and payload["fullyIdle"] is not True:
        reason = ("Completion gate: Antigravity reports active background work."
                  if payload["fullyIdle"] is False else
                  "Completion gate: Antigravity idle status is invalid; cannot verify completion.")
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return

    try:
        pending_children = incomplete_children(session_dir)
    except LockAcquisitionError as error:
        reason = (
            f"Completion gate: could not acquire session state lock while checking children ({error}); "
            "session state was not judged invalid. Retry once lock contention clears."
        )
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return
    except (OSError, ValueError):
        reason = "Completion gate: child session state is invalid; cannot verify completion."
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return
    if pending_children:
        reason = (
            "Completion gate: child session(s) not yet handed off: "
            + ", ".join(pending_children[:3])
            + (" and more" if len(pending_children) > 3 else "")
            + ". Complete the handoff before stopping, or if a child was terminated or orphaned, run "
            f"`gravitas reconcile-children --session-dir {session_dir} --dry-run` or "
            f"`gravitas cancel-children --session-dir {session_dir} --child-key {pending_children[0]} --reason \"<reason>\"`."
        )
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return

    try:
        jobs = reconcile_jobs(session_dir)
    except (LockAcquisitionError, OSError, ValueError):
        reason = "Completion gate: unable to reconcile managed jobs. Check job status before stopping."
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return
    try:
        state = load_state(session_dir)
    except LockAcquisitionError as error:
        reason = (
            f"Completion gate: could not read session state due to lock/sharing contention ({error}); "
            "retry once contention clears."
        )
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return
    running_tasks = [task for task in state.get("background_tasks", [])
                     if isinstance(task, dict) and task.get("status") == "running"]
    # A supervisor can update its metadata just before the state mirror is written.
    mirrored_ids = {task.get("id") for task in running_tasks if isinstance(task.get("id"), str)}
    running_tasks.extend({"id": job["job_id"]} for job in jobs
                         if job["status"] in ("starting", "running") and job["job_id"] not in mirrored_ids)
    if running_tasks:
        first_id = str(running_tasks[0].get("id") or "<job-id>")
        reason = (
            f"Completion gate: {len(running_tasks)} background task(s) still running. "
            f"Check `gravitas job status --session-dir \"{session_dir}\"` or cancel with "
            f"`gravitas job cancel --session-dir \"{session_dir}\" --job-id \"{first_id}\"`."
        )
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return

    # Circuit breaker: after 3+ cycles terminate safely as EXPLICITLY
    # UNVERIFIED (allows the host to stop without ever reporting false PASS).
    # This check deliberately precedes contract validation: a child session
    # that never received a contract must not loop forever on the
    # "contract missing" branch.
    cycle_count = count_stop_gate_cycles(session_dir)
    if cycle_count >= 3:
        contract_cb = load_contract(session_dir)
        evidence_cb = load_evidence(session_dir)
        if contract_cb is None:
            deficit_cb = []
            detail = "contract missing or invalid"
        else:
            states_cb = criterion_states(contract_cb, evidence_cb)
            deficit_cb = evidence_deficit(contract_cb, states_cb)
            detail = "; ".join(f"{d['criterion']} ({d['status']})" for d in deficit_cb[:5])
        reason = ("Completion gate circuit breaker: 3+ verification cycles. "
                  "Terminating as UNVERIFIED, not as completion: " + detail)
        record_stop_gate_cycle(session_dir, "allow-unverified", reason)
        print(json.dumps({
            "decision": "allow",
            "reason": reason,
        }))
        return

    contract = load_contract(session_dir)
    if contract is None:
        reason = "Completion gate: contract is missing or invalid; cannot verify completion"
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return

    # A child whose handoff already completed or whose delegation was explicitly
    # cancelled/timed out by its parent must not deadlock in validate_child_authority
    # (which only accepts status == "incomplete").
    if contract.get("parent_session"):
        try:
            reg_status = child_registration_status(session_dir, contract)
        except LockAcquisitionError as error:
            reason = (
                f"Completion gate: could not acquire session state lock while checking child registration ({error}); "
                "retry once lock contention clears."
            )
            record_stop_gate_cycle(session_dir, "continue", reason)
            print(json.dumps({"decision": "continue", "reason": reason}))
            return
        if reg_status == "complete":
            valid, chain_reason = verify_with_anchor(session_dir)
            if not valid:
                reason = f"Completion gate: evidence chain invalid ({chain_reason}); refusing completion"
                record_stop_gate_cycle(session_dir, "continue", reason)
                print(json.dumps({"decision": "continue", "reason": reason}))
                return
            completed_evidence = load_evidence(session_dir)
            if not native_mutations_settled(completed_evidence):
                reason = "Completion gate: completed child has unsettled native mutations; refusing completion"
                record_stop_gate_cycle(session_dir, "continue", reason)
                print(json.dumps({"decision": "continue", "reason": reason}))
                return
            child_criteria = contract.get("acceptance_criteria")
            if isinstance(child_criteria, list) and child_criteria:
                child_states = criterion_states(contract, completed_evidence)
                still_uncovered = [
                    criterion_id(item, index)
                    for index, item in enumerate(child_criteria, 1)
                    if child_states.get(criterion_id(item, index), {}).get("status") != "PASS"
                ]
                if still_uncovered:
                    reason = (
                        "Completion gate: completed child no longer has fresh PASS for: "
                        + ", ".join(still_uncovered)
                    )
                    record_stop_gate_cycle(session_dir, "continue", reason)
                    print(json.dumps({"decision": "continue", "reason": reason}))
                    return
            record_stop_gate_cycle(session_dir, "allow", "child already handed off")
            print(json.dumps({"decision": "allow"}))
            return
        if reg_status in ("cancelled", "timed_out"):
            reason = (
                f"Completion gate: child delegation was {reg_status} by parent; "
                "stopping as UNVERIFIED without crediting parent."
            )
            record_stop_gate_cycle(session_dir, "allow-unverified", reason)
            print(json.dumps({"decision": "allow", "reason": reason}))
            return

    try:
        validate_child_authority(session_dir, contract)
    except LockAcquisitionError as error:
        reason = (
            f"Completion gate: could not acquire session state lock while validating delegation authority ({error}); "
            "retry once lock contention clears."
        )
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return
    except (OSError, ValueError):
        reason = "Completion gate: session delegation authority is missing, changed, or revoked."
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return

    # A host idle report permits recovery from ambiguous mutations, but only
    # by recording a write boundary and validating again.
    if payload.get("fullyIdle") is True:
        valid, chain_reason = verify_with_anchor(session_dir)
        if not valid:
            reason = f"Completion gate: evidence chain invalid ({chain_reason}); refusing completion"
            record_stop_gate_cycle(session_dir, "continue", reason)
            print(json.dumps({"decision": "continue", "reason": reason}))
            return
        native_evidence = load_evidence(session_dir)
        if not native_mutations_settled(native_evidence):
            pending_events = native_mutation_events_unreconciled(native_evidence)
            if not pending_events:
                reason = "Completion gate: invalid native mutation recovery history; refusing completion."
                record_stop_gate_cycle(session_dir, "continue", reason)
                print(json.dumps({"decision": "continue", "reason": reason}))
                return
            append_evidence(session_dir, {"source": "write", "file": None,
                                          "mutation_kind": "native_host", "mutation_phase": "reconciliation",
                                          "reconciled_event_hashes": [event["event_hash"] for event in pending_events]})
            valid, _ = verify_with_anchor(session_dir)
            advisory_empty = bool(contract.get("advisory")) and (
                not isinstance(contract.get("acceptance_criteria"), list)
                or not contract.get("acceptance_criteria")
            )
            if not valid or (contract.get("provisional") is not True and not advisory_empty):
                reason = ("Completion gate: host reports idle; reconciled uncertain native operations. "
                          "Run the required validators again." if valid else
                          "Completion gate: could not anchor idle reconciliation; refusing completion.")
                record_stop_gate_cycle(session_dir, "continue", reason)
                print(json.dumps({"decision": "continue", "reason": reason}))
                return

    def _verified_delegation_complete() -> bool:
        children = state.get("child_sessions", [])
        if not isinstance(children, list):
            return False
        for item in children:
            if not isinstance(item, dict) or item.get("status") != "complete":
                continue
            child_dir = _safe_child_dir(session_dir, item.get("key"))
            if child_dir is None or not child_dir.is_dir():
                continue
            try:
                child_contract = json.loads((child_dir / "contract.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(child_contract, dict) or child_contract.get("parent_session") != session_dir.name:
                continue
            if child_registration_status(child_dir, child_contract) != "complete":
                continue
            if verify_with_anchor(child_dir)[0]:
                return True
        return False

    # Validate delegation_policy strictly before any root allow return (including
    # advisory root contracts) so malformed values fail closed and required
    # delegation cannot be satisfied by self-review or forged state.json entries.
    if not contract.get("parent_session") and "delegation_policy" in contract:
        delegation_policy = contract["delegation_policy"]
        if (
            not isinstance(delegation_policy, str)
            or delegation_policy not in ("forbidden", "allowed", "required")
        ):
            reason = f"Completion gate: invalid delegation_policy {delegation_policy!r}; refusing completion."
            record_stop_gate_cycle(session_dir, "continue", reason)
            print(json.dumps({"decision": "continue", "reason": reason}))
            return
        if delegation_policy == "required" and not _verified_delegation_complete():
            reason = (
                "Completion gate: delegation_policy='required' is not satisfied by self-review, "
                "unverified state.json entries, or incomplete/cancelled child sessions; complete at "
                "least one verified delegated child handoff before stopping."
            )
            record_stop_gate_cycle(session_dir, "continue", reason)
            print(json.dumps({"decision": "continue", "reason": reason}))
            return

    if "advisory" in contract and type(contract["advisory"]) is not bool:
        reason = "Completion gate: contract has invalid advisory flag; refusing completion."
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return
    acceptance_criteria = contract.get("acceptance_criteria")
    if contract.get("advisory") is True and (
        not isinstance(acceptance_criteria, list) or not acceptance_criteria
    ):
        valid, chain_reason = verify_with_anchor(session_dir)
        if not valid:
            reason = f"Completion gate: evidence chain invalid ({chain_reason}); refusing completion"
            record_stop_gate_cycle(session_dir, "continue", reason)
            print(json.dumps({"decision": "continue", "reason": reason}))
            return
        handoff = handoff_child(session_dir, contract)
        if handoff is not None:
            decision, handoff_reason = handoff
            if decision == "unverified":
                record_stop_gate_cycle(session_dir, "allow-unverified", handoff_reason)
                print(json.dumps({
                    "decision": "allow",
                    "reason": handoff_reason,
                }))
                return
            record_stop_gate_cycle(session_dir, "continue", handoff_reason)
            print(json.dumps({"decision": "continue", "reason": handoff_reason}))
            return
        if contract.get("provisional") is True:
            reason = ("Provisional workspace-scoped session has no task-specific acceptance criteria; "
                      "stopping as UNVERIFIED, not as verified completion")
            record_stop_gate_cycle(session_dir, "allow-unverified", reason)
            print(json.dumps({"decision": "allow", "reason": reason}))
            return
        record_stop_gate_cycle(session_dir, "allow", "advisory child complete")
        print(json.dumps({"decision": "allow"}))
        return

    if not isinstance(acceptance_criteria, list) or not acceptance_criteria:
        reason = "Completion gate: contract declares no acceptance criteria; define what done means before stopping"
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return

    evidence = load_evidence(session_dir)
    if payload.get("host") == "opencode":
        session_id = payload.get("sessionID", payload.get("session_id", ""))
        if isinstance(session_id, str) and session_id:
            evidence.extend(opencode_completion_writes(
                Path.cwd() / ".gravitas" / "opencode-completions.jsonl", session_id
            ))
    failures = load_failures(session_dir)
    if any(entry.get("_ledger_corrupt") for entry in failures):
        reason = "Completion gate: failure ledger contains invalid UTF-8; refusing completion."
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return
    # Chain integrity comes first: a rewritten/tampered ledger must not gate
    # allow no matter how convincing the verdicts look.
    valid, chain_reason = verify_with_anchor(session_dir)
    if not valid:
        reason = f"Completion gate: evidence chain invalid ({chain_reason}); refusing completion"
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return

    # Acceptance criteria gate on fresh owned evidence only. Stale PASS
    # (written before the final mutation), SUPPORTED, FAIL, BLOCKED, and
    # UNVERIFIABLE all block with the deficit action attached.
    snapshot_cache = {}
    states = criterion_states(contract, evidence, snapshot_cache)
    deficit = {item["criterion"]: item for item in evidence_deficit(contract, states)}
    uncovered = []
    for index, criterion in enumerate(acceptance_criteria, 1):
        identifier = criterion_id(criterion, index)
        if states.get(identifier, {}).get("status") != "PASS":
            need = deficit.get(identifier, {}).get("needed", "record evidence")
            uncovered.append(f"{criterion_label(criterion, index)} [{need}]")

    if uncovered:
        reason = (
            f"Completion gate: {len(uncovered)} acceptance criteria have no verification evidence: "
            + "; ".join(f'"{c}"' for c in uncovered[:3])
            + (" and more" if len(uncovered) > 3 else "")
            + ". Run the required validators and record evidence before stopping."
        )
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return

    pending_resolutions = resolution_deficits(failures, evidence, contract, snapshot_cache)
    if pending_resolutions:
        reason = ("Completion gate: resolved failures still need post-resolution evidence: "
                  + "; ".join(pending_resolutions[:3])
                  + (" and more" if len(pending_resolutions) > 3 else ""))
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return

    # Legacy command fragments are retained only as a migration diagnostic. New
    # contracts name validators, which are matched by ID and captured exit code.
    required_validators = contract.get("required_validators", [])
    declared_validators = {
        validator.get("id"): validator
        for validator in contract.get("validators", [])
        if isinstance(validator, dict) and isinstance(validator.get("id"), str)
    }
    latest = latest_validator_results(evidence)
    missing_validators = []
    for requirement in required_validators:
        matching = [entry for entry in evidence if isinstance(entry, dict)
                    and entry.get("source") == "validator"
                    and legacy_requirement_met(requirement, entry)]
        current = matching[-1] if matching else None
        validator_id = current.get("validator_id") if current is not None else None
        if (current is None
                or not isinstance(validator_id, str)
                or latest.get(validator_id) is not current
                or not owned_validator_pass(current)
                or not matches_contract(current, contract)
                or not is_fresh(current, evidence, snapshot_cache)):
            missing_validators.append(requirement)
    missing_validators.extend(
        validator_id for validator_id, validator in declared_validators.items()
        if validator_id not in latest
        or not declared_validator_pass(latest[validator_id], validator)
        or not matches_contract(latest[validator_id], contract)
        or not is_fresh(latest[validator_id], evidence, snapshot_cache)
    )
    if missing_validators:
        reason = "Completion gate: required validators missing or failing: " + ", ".join(missing_validators)
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return

    # Check for unresolved failures
    known_failures = active_failures(failures, resolution_records(evidence))
    if known_failures:
        reason = (
            f"Completion gate: {len(known_failures)} known failures are unresolved: "
            + "; ".join(str(f) for f in known_failures[:2])
            + ". Resolve these before stopping."
        )
        record_stop_gate_cycle(session_dir, "continue", reason)
        print(json.dumps({"decision": "continue", "reason": reason}))
        return

    # A child's own verification is only half the contract: hand the result
    # to the parent before the child can stop. The parent gate remains the
    # separate authority for parent criteria.
    handoff = handoff_child(session_dir, contract)
    if handoff is not None:
        decision, handoff_reason = handoff
        if decision == "unverified":
            record_stop_gate_cycle(session_dir, "allow-unverified", handoff_reason)
            print(json.dumps({
                "decision": "allow",
                "reason": handoff_reason,
            }))
            return
        record_stop_gate_cycle(session_dir, "continue", handoff_reason)
        print(json.dumps({"decision": "continue", "reason": handoff_reason}))
        return

    # All checks passed
    record_stop_gate_cycle(session_dir, "allow", "all criteria covered")
    print(json.dumps({"decision": "allow"}))


if __name__ == "__main__":
    ensure_jsonschema_runtime()
    try:
        main()
    except Exception as error:
        # Antigravity ignores failed hook processes, so return a valid
        # continuation decision even when session data or the gate fails.
        print(f"Gravitas Stop internal error: {type(error).__name__}", file=sys.stderr)
        print(json.dumps({"decision": "continue",
                          "reason": "Completion gate encountered an internal error; cannot verify completion"}))
