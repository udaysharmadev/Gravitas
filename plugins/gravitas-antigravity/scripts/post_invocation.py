#!/usr/bin/env python3
"""Gravitas PostInvocation hook.

After each invocation, persists durable session state to .gravitas/sessions/
for interruption recovery.

Input (stdin): JSON with session context
Output: Writes/updates .gravitas/sessions/<task-id>/state.json
"""
from __future__ import annotations
import json
import sys
from pathlib import Path
from hook_runtime import ensure_jsonschema_runtime
from datetime import datetime, timezone
from impact_graph import build_impact_graph
from child_session import claim_pending_child, save_state, state_lock
from evidence_chain import resolution_matches, verified_resolution_records, verify_with_anchor
from session_context import conversation_key, enter_workspace, session_dir_for_payload
from gravitas_evidence import criterion_states


def load_state(session_dir: Path) -> dict:
    state_path = session_dir / "state.json"
    if state_path.exists():
        with open(state_path) as f:
            return json.load(f)
    return {
        "phase": "recon",
        "completed_criteria": [],
        "pending_criteria": [],
        "files_touched": [],
        "known_failures": [],
        "last_successful_action": None,
        "next_action": None
    }


def update_state_from_evidence(
    state: dict, session_dir: Path, contract: dict | None = None
) -> dict:
    """Update state by reading the evidence ledger."""
    evidence_path = session_dir / "evidence.jsonl"
    entries = []
    if evidence_path.exists():
        with open(evidence_path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                    if isinstance(entry, dict):
                        entries.append(entry)
                except json.JSONDecodeError:
                    pass

    files_touched = set(state.get("files_touched", []))
    read_files = set(state.get("read_files", []))

    for entry in entries:
        if entry.get("source") == "write" and entry.get("file"):
            files_touched.add(entry["file"])
        if entry.get("source") == "read" and entry.get("file"):
            read_files.add(entry["file"])

    state["files_touched"] = sorted(files_touched)
    state["read_files"] = sorted(read_files)

    if contract is None:
        contract_path = session_dir / "contract.json"
        try:
            contract = json.loads(contract_path.read_text(encoding="utf-8")) if contract_path.is_file() else {}
        except (OSError, ValueError):
            contract = {}
        if not isinstance(contract, dict):
            contract = {}

    valid = (evidence_path.is_file() and not session_dir.name.startswith("opencode-")
             and verify_with_anchor(session_dir)[0])
    states = criterion_states(contract, entries if valid else [])
    state["completed_criteria"] = sorted(
        identifier for identifier, info in states.items() if info["status"] == "PASS"
    )
    state["pending_criteria"] = [
        identifier for identifier, info in states.items() if info["status"] != "PASS"
    ]

    if state["files_touched"]:
        graph, targets = build_impact_graph(Path.cwd(), state["files_touched"])
        state["impact_graph"] = graph
        state["verification_targets"] = targets

    failures_path = session_dir / "failures.jsonl"
    if failures_path.exists():
        latest_by_fingerprint = {}
        unkeyed = []
        failures = []
        for line in failures_path.read_text().splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            failures.append(entry)
        resolutions = {}
        if any(entry.get("resolved") is True for entry in failures):
            resolutions = verified_resolution_records(session_dir)
        for entry in failures:
            fingerprint = entry.get("fingerprint")
            if fingerprint:
                latest_by_fingerprint[fingerprint] = entry
            elif not resolution_matches(entry, resolutions.get(entry.get("resolution_id"))):
                unkeyed.append(entry)
        state["known_failures"] = unkeyed + [
            entry for entry in latest_by_fingerprint.values()
            if not resolution_matches(entry, resolutions.get(entry.get("resolution_id")))
        ]

    coverage = {identifier: info["status"] for identifier, info in states.items()}
    (session_dir / "coverage.json").write_text(json.dumps(coverage, indent=2) + "\n")
    return state


def main():
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        payload = {}

    try:
        enter_workspace(payload)
    except (OSError, ValueError):
        print(json.dumps({"injectSteps": [], "terminationBehavior": ""}))
        return

    has_conversation = bool(conversation_key(payload))
    session_dir = claim_pending_child(payload) or session_dir_for_payload(
        payload, create=not has_conversation
    )
    if session_dir is None:
        print(json.dumps({"injectSteps": [], "terminationBehavior": ""}))
        return

    contract_path = session_dir / "contract.json"
    if has_conversation and not contract_path.is_file():
        print(json.dumps({"injectSteps": [], "terminationBehavior": ""}))
        return
    try:
        contract = json.loads(contract_path.read_text(encoding="utf-8")) if contract_path.is_file() else {}
    except (OSError, ValueError):
        print(json.dumps({"injectSteps": [], "terminationBehavior": ""}))
        return
    if not isinstance(contract, dict):
        print(json.dumps({"injectSteps": [], "terminationBehavior": ""}))
        return

    with state_lock(session_dir):
        state = load_state(session_dir)
        state = update_state_from_evidence(state, session_dir, contract)
        state["last_updated"] = datetime.now(timezone.utc).isoformat()
        save_state(session_dir, state)
    print(json.dumps({"injectSteps": [], "terminationBehavior": ""}))


if __name__ == "__main__":
    ensure_jsonschema_runtime()
    main()
