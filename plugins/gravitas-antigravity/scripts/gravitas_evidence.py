#!/usr/bin/env python3
"""Requirement-evidence graph: per-criterion states from ledger evidence.

States: PENDING (no evidence), SUPPORTED (non-owned evidence only -- never
gates completion), PASS (fresh Gravitas-owned validator PASS), FAIL
(latest owned verdict is FAIL), BLOCKED (contract-declared with reason),
UNVERIFIABLE (reproduction impossible, recorded with reason).

Freshness uses the ledger's validation-start boundary to order native writes.
OpenCode completion events live in a separate file, so their timestamps are
still needed to compare them with a validator run.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from evidence_chain import sha256

STATES = ("PENDING", "SUPPORTED", "PASS", "FAIL", "BLOCKED", "UNVERIFIABLE")

OWNED_SOURCES = ("validator",)

UNKNOWN_WRITE_TIME = datetime.max.replace(tzinfo=timezone.utc)


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def owned_validator_pass(entry: dict) -> bool:
    """Only Gravitas-owned executions are completion-grade evidence."""
    return (
        entry.get("source") == "validator"
        and entry.get("verdict") == "PASS"
        and type(entry.get("exit_code")) is int
        and entry.get("exit_code") == 0
        and entry.get("timed_out") is False
        and entry.get("leftover_processes") is False
        and entry.get("source_snapshot_incomplete") is False
        and (
            (entry.get("git_snapshot_status") == "captured"
             and entry.get("source_snapshot_changed") is False
             and isinstance(entry.get("working_tree_sha256"), str)
             and len(entry["working_tree_sha256"]) == 64
             and all(c in "0123456789abcdef" for c in entry["working_tree_sha256"]))
            or (entry.get("git_snapshot_status") == "not_git"
                and "source_snapshot_changed" in entry
                and entry["source_snapshot_changed"] is None
                and "working_tree_sha256" in entry
                and entry["working_tree_sha256"] is None)
        )
        and isinstance(entry.get("validator_id"), str)
        and isinstance(entry.get("event_hash"), str)
    )


def declared_validator_pass(entry: dict, validator: dict) -> bool:
    """Require completion evidence to use the contract-declared argv."""
    return (
        owned_validator_pass(entry)
        and entry.get("command") == validator.get("command")
    )


def matches_contract(entry: dict, contract: dict) -> bool:
    """Legacy, malformed, or differently bound validator records cannot pass."""
    return entry.get("contract_changed") is False and entry.get("contract_sha256") == sha256(contract)


def last_write_time(evidence: list[dict]) -> datetime | None:
    latest = None
    for entry in evidence:
        if isinstance(entry, dict) and entry.get("source") == "write":
            moment = parse_time(entry.get("timestamp"))
            if moment is None:
                return UNKNOWN_WRITE_TIME
            if latest is None or moment > latest:
                latest = moment
    return latest


def opencode_completion_writes(path, session_id: str) -> list[dict]:
    """Treat session-matched mutation attempts as dirty, even on failure."""
    if not session_id:
        return []
    path = Path(path)
    if not path.exists():
        return []
    writes = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except (ValueError, TypeError):
            # A damaged shared record cannot be attributed to a session or
            # ordered relative to validation. Preserve that uncertainty.
            writes.append({"source": "write", "file": None, "timestamp": None,
                           "opencode_session_id": session_id})
            continue
        if not isinstance(entry, dict) or not isinstance(entry.get("session_id"), str) or not entry.get("session_id"):
            writes.append({"source": "write", "file": None, "timestamp": None,
                           "opencode_session_id": session_id})
            continue
        if entry["session_id"] != session_id:
            continue
        tool = entry.get("tool")
        # The producer only writes mutation-capable tools. An unrecognized
        # name cannot establish that an operation was read-only.
        mutating = tool != "bash"
        if tool == "bash":
            args = entry.get("args")
            command = args.get("command") if isinstance(args, dict) else None
            if isinstance(command, str) and command:
                from gravitas_action import classify_shell
                mutating = classify_shell(command).get("mutation") in (
                    "mutation", "destructive", "write"
                )
            else:
                mutating = True
        if not mutating:
            continue
        writes.append({
            "source": "write",
            "file": None,
            "timestamp": entry.get("timestamp"),
            "opencode_session_id": session_id,
            "completion_tool": tool,
        })
    return writes


def native_mutation_events_unreconciled(evidence: list[dict]) -> list[dict] | None:
    """Apply recovery only to explicitly named event hashes, never later writes."""
    outstanding = {}
    for event in evidence:
        if not isinstance(event, dict) or event.get("mutation_kind") not in ("native_file", "native_shell", "native_host", "native_validator"):
            continue
        if event.get("mutation_phase") == "reconciliation":
            hashes = event.get("reconciled_event_hashes")
            if (not isinstance(hashes, list) or not hashes or
                    not all(isinstance(item, str) for item in hashes) or
                    len(set(hashes)) != len(hashes) or not set(hashes).issubset(outstanding)):
                return None
            for item in hashes:
                del outstanding[item]
        else:
            identifier = event.get("event_hash")
            if not isinstance(identifier, str) or identifier in outstanding:
                return None
            outstanding[identifier] = event
    return list(outstanding.values())


def native_validator_match(entry: dict, evidence: list[dict]) -> tuple[dict, dict] | None:
    """Match one owned Git-backed run to one authorized native wrapper and post event."""
    identifier = entry.get("native_operation_id")
    if not isinstance(identifier, str) or len(identifier) != 64 or any(c not in "0123456789abcdef" for c in identifier):
        return None
    events = native_mutation_events_unreconciled(evidence)
    if events is None:
        return None
    associated = [event for event in events if event.get("mutation_kind") == "native_validator" and event.get("mutation_id") == identifier]
    intents = [event for event in associated if event.get("mutation_phase") == "intent"]
    completions = [event for event in associated if event.get("mutation_phase") == "completion"]
    runs = [event for event in evidence if isinstance(event, dict) and event.get("source") == "validator"
            and event.get("native_operation_id") == identifier]
    if len(associated) != 2 or len(intents) != 1 or len(completions) != 1 or len(runs) != 1 or runs[0] is not entry:
        return None
    intent, completion = intents[0], completions[0]
    call_hash = intent.get("native_command_sha256")
    if (not isinstance(call_hash, str) or len(call_hash) != 64 or any(c not in "0123456789abcdef" for c in call_hash)
            or not owned_validator_pass(entry) or entry.get("git_snapshot_status") != "captured"
            or completion.get("source") != "write" or completion.get("success") is not True
            or intent.get("source") != "write"
            or completion.get("native_command_sha256") != intent.get("native_command_sha256")
            or entry.get("validator_id") != intent.get("validator_id")
            or entry.get("criterion_ids") != intent.get("criterion_ids")
            or entry.get("command_sha256") != intent.get("native_validator_command_sha256")
            or entry.get("contract_sha256") != intent.get("contract_sha256")
            or entry.get("validation_start_head") != intent.get("event_hash")
            or evidence.index(intent) >= evidence.index(entry)
            or evidence.index(entry) >= evidence.index(completion)
            or evidence.index(intent) >= evidence.index(completion)):
        return None
    return intent, completion


def native_mutations_settled(evidence: list[dict], own_validator_id: str | None = None) -> bool:
    """Require file completion or host-idle reconciliation of shell activity."""
    events = native_mutation_events_unreconciled(evidence)
    if events is None:
        return False
    operations = {}
    validators = set()
    invalid = False
    for event in events:
        phase = event.get("mutation_phase")
        kind = event.get("mutation_kind")
        identifier = event.get("mutation_id")
        if not isinstance(identifier, str) or len(identifier) != 64 or any(c not in "0123456789abcdef" for c in identifier):
            invalid = True
        elif kind == "native_validator":
            if identifier != own_validator_id:
                validators.add(identifier)
        elif phase == "intent" and kind in ("native_file", "native_shell") and identifier not in operations:
            operations[identifier] = (kind, False)
        elif phase == "completion" and kind == "native_file" and operations.get(identifier) == (kind, False):
            operations[identifier] = (kind, True)
        else:
            invalid = True
    for identifier in validators:
        runs = [entry for entry in evidence if isinstance(entry, dict) and entry.get("source") == "validator"
                and entry.get("native_operation_id") == identifier]
        if len(runs) != 1 or native_validator_match(runs[0], evidence) is None:
            return False
    return not invalid and all(done for _, done in operations.values())


# Compatibility for callers of the previous file-only names.
native_file_events_unreconciled = native_mutation_events_unreconciled
native_file_operations_settled = native_mutations_settled


def is_fresh(entry: dict, evidence: list[dict], snapshot_cache: dict | None = None) -> bool:
    # The starting ledger head identifies the boundary before execution.
    # A missing or ambiguous boundary cannot prove a complete validation.
    if "validation_start_head" not in entry:
        return False
    end = next((i for i, event in enumerate(evidence) if event is entry), None)
    if end is None:
        return False
    start_head = entry["validation_start_head"]
    if start_head is None:
        start = -1
    elif isinstance(start_head, str) and start_head:
        positions = [i for i, event in enumerate(evidence[:end])
                     if isinstance(event, dict) and event.get("event_hash") == start_head]
        if len(positions) != 1:
            return False
        start = positions[0]
    else:
        return False
    native_match = None
    if entry.get("native_operation_id") is not None:
        native_match = native_validator_match(entry, evidence)
        if native_match is None or evidence.index(native_match[0]) > start:
            return False
    ignored_completion = native_match[1] if native_match else None
    # A later fully correlated validator that saw the same source snapshot
    # is not a source mutation. Unmatched or failed calls remain writes.
    harmless = set()
    if entry.get("git_snapshot_status") == "captured":
        for later in evidence[end + 1:]:
            if not isinstance(later, dict) or later.get("source") != "validator":
                continue
            match = native_validator_match(later, evidence)
            if (match and evidence.index(match[0]) > end
                    and later.get("working_tree_sha256") == entry.get("working_tree_sha256")
                    and later.get("git_head") == entry.get("git_head")
                    and later.get("contract_sha256") == entry.get("contract_sha256")):
                harmless.update(id(event) for event in match)
    # File completions must match; shell actions require a later host-idle
    # boundary because a PostToolUse event may precede asynchronous exit.
    if not native_mutations_settled(evidence[:start + 1], entry.get("native_operation_id") if native_match else None):
        return False
    # OpenCode completions come from a separate log, so list position does
    # not order them relative to native ledger entries.
    if any(isinstance(event, dict) and event.get("source") == "write"
           and event is not ignored_completion
           and id(event) not in harmless
           and "opencode_session_id" not in event for event in evidence[start + 1:]):
        return False
    moment = parse_time(entry.get("timestamp"))
    if moment is None:
        return False
    cutoff = last_write_time([
        event for event in evidence
        if event is not ignored_completion and event.get("opencode_session_id")
    ])
    if cutoff is UNKNOWN_WRITE_TIME:
        return False
    if cutoff is not None and moment <= cutoff:
        return False
    if entry.get("git_snapshot_status") == "captured":
        from gravitas_action import confine_cwd
        from validator_runner import git_snapshot
        raw = entry.get("working_directory")
        if "git_head" not in entry or not isinstance(raw, str) or not Path(raw).is_absolute():
            return False
        try:
            directory = confine_cwd(raw)
        except (OSError, ValueError):
            return False
        cache = snapshot_cache if snapshot_cache is not None else {}
        key = str(directory)
        if key not in cache:
            cache[key] = git_snapshot(directory)
        snapshot = cache[key]
        if (snapshot.get("git_snapshot_status") != "captured"
                or snapshot.get("git_head") != entry.get("git_head")
                or snapshot.get("working_tree_sha256") != entry.get("working_tree_sha256")):
            return False
    return True


def latest_validator_results(evidence: list[dict]) -> dict[str, dict]:
    """Return the last owned execution for each validator in ledger order."""
    latest = {}
    for entry in evidence:
        if not isinstance(entry, dict) or entry.get("source") not in OWNED_SOURCES:
            continue
        identifier = entry.get("validator_id")
        if isinstance(identifier, str) and identifier:
            latest[identifier] = entry
    return latest


def criterion_states(contract: dict, evidence: list[dict], snapshot_cache: dict | None = None) -> dict:
    """Map criterion id -> {statement, status, evidence, fresh}."""
    evidence = [entry for entry in evidence if isinstance(entry, dict)]
    snapshot_cache = snapshot_cache if snapshot_cache is not None else {}
    validators = {
        item["id"]: item for item in contract.get("validators", [])
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    latest = latest_validator_results(evidence)
    states = {}
    for index, criterion in enumerate(contract.get("acceptance_criteria", []), 1):
        if isinstance(criterion, dict):
            identifier = criterion.get("id", f"AC{index}")
            statement = criterion.get("statement", identifier)
            declared = criterion.get("status")
        else:
            identifier = f"AC{index}"
            statement = str(criterion)
            declared = None
        if declared in ("BLOCKED", "UNVERIFIABLE") and isinstance(criterion, dict) and criterion.get("reason"):
            states[identifier] = {"statement": statement, "status": declared,
                                  "evidence": [], "fresh": False,
                                  "reason": criterion["reason"]}
            continue
        linked = [e for e in evidence if identifier in (e.get("criterion_ids", []) or [])]
        owned = [e for e in linked if e.get("source") in OWNED_SOURCES]
        assigned = set(criterion.get("validators", []) or []) if isinstance(criterion, dict) else set()
        assigned.update(
            validator_id for validator_id, validator in validators.items()
            if identifier in (validator.get("criterion_ids", []) or [])
        )
        if not assigned:
            assigned = {e.get("validator_id") for e in owned
                        if isinstance(e.get("validator_id"), str)}
        validator_statuses = {}
        for validator_id in sorted(assigned):
            current = latest.get(validator_id)
            if current and is_fresh(current, evidence, snapshot_cache) and current.get("verdict") == "FAIL":
                validator_statuses[validator_id] = "FAIL"
                continue
            bound_pass = None
            for entry in evidence:
                if entry.get("source") not in OWNED_SOURCES or entry.get("validator_id") != validator_id:
                    continue
                passing = (
                    declared_validator_pass(entry, validators[validator_id])
                    if validator_id in validators else owned_validator_pass(entry) and not validators
                )
                # A failed or unverifiable execution revokes prior criterion credit,
                # including executions that omitted --criterion-id.
                if not passing or not matches_contract(entry, contract) or not is_fresh(entry, evidence, snapshot_cache):
                    bound_pass = None
                elif identifier in (entry.get("criterion_ids", []) or []):
                    bound_pass = entry
            validator_statuses[validator_id] = "PASS" if bound_pass is not None else "PENDING"
        fresh_pass = bool(validator_statuses) and all(
            status == "PASS" for status in validator_statuses.values()
        )
        fresh_fail = "FAIL" in validator_statuses.values()
        stale_owned = [e for e in owned if not is_fresh(e, evidence, snapshot_cache) or not matches_contract(e, contract)]
        reproducer = [e for e in linked if e.get("source") == "reproducer"]
        unverifiable = [e for e in reproducer if e.get("verdict") == "UNVERIFIABLE"]
        other = [e for e in linked if e.get("source") not in OWNED_SOURCES + ("reproducer",)
                 and e.get("verdict") in ("PASS", "CONDITIONAL_PASS")]
        if fresh_pass:
            status = "PASS"
        elif unverifiable:
            status = "UNVERIFIABLE"
        elif fresh_fail:
            status = "FAIL"
        elif other or reproducer:
            status = "SUPPORTED"
        else:
            status = "PENDING"
        states[identifier] = {
            "statement": statement,
            "status": status,
            "evidence": [e.get("event_hash", e.get("evidence", "")) for e in linked],
            "fresh": bool(fresh_pass),
            "stale_owned": len(stale_owned),
            "validators": validator_statuses,
        }
    return states


def evidence_deficit(contract: dict, states: dict) -> list[dict]:
    """Ordered next-actions from evidence gaps (PENDING first)."""
    order = {"PENDING": 0, "FAIL": 1, "UNVERIFIABLE": 2, "SUPPORTED": 3}
    deficit = []
    for identifier, info in states.items():
        status = info["status"]
        if status == "PASS":
            continue
        if status == "PENDING":
            need = ("run a contract-declared validator covering this criterion "
                    "through gravitas validator and bind it with --criterion-id")
        elif status == "FAIL":
            need = "diagnose the latest FAIL evidence, change the approach, then re-run"
        elif status == "UNVERIFIABLE":
            need = "reproduction impossible as recorded; amend the contract explicitly to proceed"
        else:
            need = ("non-owned evidence only; run a Gravitas-owned validator "
                    "after the final mutation for completion-grade proof")
        missing_validators = [
            validator_id for validator_id, verdict in info.get("validators", {}).items()
            if verdict != "PASS"
        ]
        if missing_validators:
            need += " (validators: " + ", ".join(missing_validators) + ")"
        deficit.append({"criterion": identifier, "status": status,
                        "statement": info["statement"], "needed": need,
                        "stale_owned": info.get("stale_owned", 0)})
    return sorted(deficit, key=lambda d: (order.get(d["status"], 9), d["criterion"]))
