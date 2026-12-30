#!/usr/bin/env python3
"""Gravitas session initializer.

Creates a new .gravitas/sessions/<task-id>/ directory with:
- contract.json from the provided task contract
- state.json with initial state
- empty evidence.jsonl and failures.jsonl

Usage: python init_session.py --contract contract.json [--task-id my-task]
"""
from __future__ import annotations
import json
import argparse
import os
import re
from datetime import datetime, timezone, date
from pathlib import Path
from evidence_chain import atomic_write_text, file_lock
from gravitas_policy import MODE_ALIASES, MODES, READ_ONLY_MODES, normalize_mode
from session_context import conversation_key

VALID_DELEGATION_POLICIES = frozenset({"forbidden", "allowed", "required"})


def criterion_ids(contract: dict) -> list[str]:
    result = []
    for index, criterion in enumerate(contract.get("acceptance_criteria", []), 1):
        if isinstance(criterion, dict) and isinstance(criterion.get("id"), str) and criterion["id"].strip():
            result.append(criterion["id"].strip())
        else:
            result.append(f"AC{index}")
    return result


def validate_contract(contract: object, parser: argparse.ArgumentParser) -> dict:
    if not isinstance(contract, dict):
        parser.error("contract must be a JSON object")
    mode = contract.get("mode")
    if mode not in MODES and mode not in MODE_ALIASES:
        parser.error(f"unknown mode {mode!r}; valid modes: {sorted(MODES)} and aliases: {sorted(MODE_ALIASES)}")
    if not isinstance(contract.get("objective"), str) or not contract["objective"].strip():
        parser.error("contract objective must be a non-empty string")
    if "acceptance_criteria" in contract and not isinstance(contract["acceptance_criteria"], list):
        parser.error("contract acceptance_criteria must be a list")
    return contract


def validate_formal_contract(contract: object) -> dict:
    """Validate a formal (non-provisional) task contract before promoting a session."""
    if not isinstance(contract, dict):
        raise ValueError("contract must be a JSON object")
    raw_mode = contract.get("mode")
    if not isinstance(raw_mode, str) or (raw_mode not in MODES and raw_mode not in MODE_ALIASES):
        raise ValueError(f"unknown mode {raw_mode!r}; valid modes: {sorted(MODES)} and aliases: {sorted(MODE_ALIASES)}")
    mode = normalize_mode(raw_mode)
    objective = contract.get("objective")
    if not isinstance(objective, str) or not objective.strip():
        raise ValueError("contract objective must be a non-empty string")
    if "provisional" in contract:
        provisional = contract["provisional"]
        if type(provisional) is not bool:
            raise ValueError("contract provisional must be a boolean")
        if provisional:
            raise ValueError("formal contract cannot have provisional=true")
    if "advisory" in contract:
        if type(contract["advisory"]) is not bool:
            raise ValueError("contract advisory must be a boolean")
        if contract["advisory"] is True:
            raise ValueError("formal root contract cannot have advisory=true")
    if "parent_session" in contract or "child_key" in contract:
        raise ValueError("formal root contract cannot declare parent_session or child_key")
    if "task_id" in contract:
        tid = contract["task_id"]
        if (
            not isinstance(tid, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", tid)
            or tid in {".", ".."}
        ):
            raise ValueError("contract task_id must be 1-128 safe characters (letters, numbers, dot, underscore, hyphen)")
    for req_field in ("required_validators", "optional_validators"):
        if req_field in contract:
            items = contract[req_field]
            if not isinstance(items, list) or any(not isinstance(item, str) or not item.strip() for item in items):
                raise ValueError(f"contract {req_field} must be a list of non-empty strings")
    criteria = contract.get("acceptance_criteria")
    if not isinstance(criteria, list) or not criteria:
        raise ValueError("formal contract must declare a non-empty acceptance_criteria list")
    seen_ids: set[str] = set()
    for index, item in enumerate(criteria, 1):
        if isinstance(item, str):
            if not item.strip():
                raise ValueError(f"acceptance_criteria[{index - 1}] must be non-empty")
            cid = f"AC{index}"
        elif isinstance(item, dict):
            cid = item.get("id")
            statement = item.get("statement")
            if not isinstance(cid, str) or not cid.strip():
                raise ValueError(f"acceptance_criteria[{index - 1}].id must be a non-empty string")
            if not isinstance(statement, str) or not statement.strip():
                raise ValueError(f"acceptance_criteria[{index - 1}].statement must be a non-empty string")
            cid = cid.strip()
        else:
            raise ValueError(f"acceptance_criteria[{index - 1}] must be a string or object")
        if cid in seen_ids:
            raise ValueError(f"duplicate acceptance criterion id {cid!r}")
        seen_ids.add(cid)
    scope = contract.get("allowed_write_scope")
    if mode not in READ_ONLY_MODES:
        if not isinstance(scope, list) or not scope or any(not isinstance(p, str) or not p.strip() for p in scope):
            raise ValueError("formal non-read-only contract requires a non-empty allowed_write_scope list")
    elif "allowed_write_scope" in contract:
        if not isinstance(scope, list) or any(not isinstance(p, str) or not p.strip() for p in scope):
            raise ValueError("contract allowed_write_scope must be a list of non-empty strings")
    if "forbidden_scope" in contract:
        forbidden = contract["forbidden_scope"]
        if not isinstance(forbidden, list) or any(not isinstance(p, str) or not p.strip() for p in forbidden):
            raise ValueError("contract forbidden_scope must be a list of non-empty strings")
    if "delegation_policy" in contract:
        policy = contract["delegation_policy"]
        if not isinstance(policy, str) or policy not in VALID_DELEGATION_POLICIES:
            raise ValueError(
                f"invalid delegation_policy {policy!r}; expected one of {sorted(VALID_DELEGATION_POLICIES)}"
            )
    if "validators" in contract:
        validators = contract["validators"]
        if not isinstance(validators, list):
            raise ValueError("contract validators must be a list")
        validator_ids: set[str] = set()
        for index, validator in enumerate(validators):
            if not isinstance(validator, dict):
                raise ValueError(f"validators[{index}] must be an object")
            vid = validator.get("id")
            command = validator.get("command")
            if not isinstance(vid, str) or not vid.strip():
                raise ValueError(f"validators[{index}].id must be a non-empty string")
            if vid in validator_ids:
                raise ValueError(f"duplicate validator id {vid!r}")
            validator_ids.add(vid)
            if not isinstance(command, list) or not command or any(not isinstance(part, str) for part in command):
                raise ValueError(f"validators[{index}].command must be a non-empty list of strings")
            cids = validator.get("criterion_ids")
            if cids is not None and (not isinstance(cids, list) or any(not isinstance(c, str) for c in cids)):
                raise ValueError(f"validators[{index}].criterion_ids must be a list of strings")
    return dict(contract)


def _atomic_write_json(target: Path, data: dict) -> None:
    atomic_write_text(target, json.dumps(data, indent=2), fsync=False)


def resolve_formalize_target(
    *,
    workspace: str | Path | None = None,
    session_dir: str | Path | None = None,
    conversation_id: str | None = None,
    task_id: str | None = None,
    create: bool = False,
) -> Path:
    """Deterministically resolve and validate a formalisation target directory.

    Relative ``session_dir`` values resolve against ``workspace`` (default:
    current working directory). By default (``create=False``), refuses to
    silently create a new session directory when the target does not already
    exist so running from the wrong directory cannot write phantom state into
    an unrelated repository.
    """
    if isinstance(workspace, str) and not workspace.strip():
        raise ValueError("workspace must be a non-empty directory path")
    workspace_root = Path(workspace).resolve() if workspace is not None else Path.cwd().resolve()
    if not workspace_root.is_dir():
        raise ValueError(f"workspace directory does not exist: {workspace_root}")
    sessions_root = (workspace_root / ".gravitas" / "sessions").resolve()

    if session_dir is not None:
        raw_session = Path(session_dir)
        resolved = raw_session.resolve() if raw_session.is_absolute() else (workspace_root / raw_session).resolve()
        if resolved.parent != sessions_root or resolved.name in ("", ".", ".."):
            # Detect a valid session directory belonging to a different workspace
            # and give an explicit --workspace recovery hint instead of redirecting.
            if (
                resolved.is_dir()
                and resolved.parent.name == "sessions"
                and resolved.parent.parent.name == ".gravitas"
            ):
                other_ws = resolved.parent.parent.parent
                raise ValueError(
                    f"session_dir {resolved} belongs to workspace {other_ws}, not {workspace_root}; "
                    f"re-run with `--workspace \"{other_ws}\"` or from that workspace directory"
                )
            raise ValueError(
                f"session_dir must be directly under {sessions_root} (got {resolved})"
            )
        target = resolved
    elif conversation_id is not None:
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("conversation_id must be a non-empty string")
        key = conversation_key({"conversationId": conversation_id})
        if not key:
            raise ValueError("conversation_id must be a non-empty string")
        target = (sessions_root / key).resolve()
        if target.parent != sessions_root or target.name != key:
            raise ValueError(f"conversation session path escapes {sessions_root}")
    elif task_id is not None:
        if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", task_id) or task_id in {".", ".."}:
            raise ValueError("task_id must be 1-128 characters using letters, numbers, dot, underscore, or hyphen")
        target = (sessions_root / task_id).resolve()
        if target.parent != sessions_root or target.name != task_id:
            raise ValueError(f"task session path escapes {sessions_root}")
    else:
        raise ValueError("one of --conversation-id, --session-dir, or --task-id is required")

    if not create and not target.is_dir():
        raise ValueError(
            f"session directory does not exist under {sessions_root}: {target}. "
            "Check that you are targeting the session's actual workspace with `--workspace <dir>`, "
            "or pass `--create` to intentionally create a new formal session."
        )
    return target


def formalize_session(
    session_dir: Path,
    contract: dict,
    *,
    task_id: str | None = None,
    create: bool = False,
    replace: bool = False,
) -> dict:
    """Promote a provisional (or new) root session to a validated formal contract.

    Preserves existing evidence ledgers, read/file history, extra state keys,
    and timestamps. Refuses to silently create missing session directories
    unless ``create=True``. Repeated formalisation with the identical contract
    is an idempotent no-op; overwriting an already-formalised session with a
    different contract requires ``replace=True``. Refuses to formalize a
    delegated child session so children cannot escalate or detach from parent
    authority.
    """
    validated = validate_formal_contract(contract)
    if not create and not session_dir.is_dir():
        raise ValueError(
            f"session directory does not exist: {session_dir}. "
            "Pass the correct `--workspace <dir>` or `--create` to intentionally create a new formal session."
        )
    if create:
        session_dir.mkdir(parents=True, exist_ok=True)
    with file_lock(session_dir / ".state.lock"):
        contract_path = session_dir / "contract.json"
        existing_contract: dict = {}
        if contract_path.is_file():
            try:
                loaded = json.loads(contract_path.read_text(encoding="utf-8"))
                if not isinstance(loaded, dict):
                    raise ValueError("existing contract.json must contain a JSON object")
                existing_contract = loaded
            except (OSError, json.JSONDecodeError) as error:
                raise ValueError(f"existing contract.json is unreadable: {error}") from error
        if existing_contract.get("parent_session"):
            raise ValueError("cannot formalize a delegated child session; authority is derived from its parent")

        promoted = dict(validated)
        promoted.pop("provisional", None)
        session_key = str(existing_contract.get("session_key") or session_dir.name)
        promoted["session_key"] = session_key

        already_formal = bool(existing_contract) and existing_contract.get("provisional") is not True
        if already_formal:
            if existing_contract == promoted:
                return {
                    "session_id": session_key,
                    "session_dir": str(session_dir.resolve()),
                    "mode": promoted.get("mode", "implement"),
                    "provisional": False,
                    "already_formalized": True,
                    "changed": False,
                    "criteria_count": len(promoted.get("acceptance_criteria", [])),
                    "budget": promoted.get("budget", promoted.get("budget_profile", "balanced")),
                    "delegation_policy": promoted.get("delegation_policy", "allowed"),
                }
            if not replace:
                raise ValueError(
                    "session is already formalized with a different contract; "
                    "pass `--replace` to update it intentionally"
                )

        now = datetime.now(timezone.utc).isoformat()
        state_path = session_dir / "state.json"
        existing_state: dict = {}
        if state_path.is_file():
            try:
                loaded_state = json.loads(state_path.read_text(encoding="utf-8"))
                if not isinstance(loaded_state, dict):
                    raise ValueError("existing state.json must contain a JSON object")
                existing_state = loaded_state
            except (OSError, json.JSONDecodeError) as error:
                raise ValueError(f"existing state.json is unreadable: {error}") from error
        if existing_state.get("parent_session"):
            raise ValueError("cannot formalize a delegated child session; authority is derived from its parent")

        existing_completed = existing_state.get("completed_criteria", [])
        if not isinstance(existing_completed, list):
            raise ValueError("existing state.json completed_criteria must be a list")
        new_criteria = criterion_ids(promoted)
        completed = [
            cid for cid in existing_completed
            if isinstance(cid, str) and cid in new_criteria
        ]
        pending = [cid for cid in new_criteria if cid not in completed]

        state = dict(existing_state)
        state.update({
            "task_id": task_id or promoted.get("task_id") or existing_state.get("task_id") or session_key,
            "session_key": session_key,
            "contract": "./contract.json",
            "phase": existing_state.get("phase") or "recon",
            "completed_criteria": completed,
            "pending_criteria": pending,
            "files_touched": existing_state.get("files_touched", []),
            "known_failures": existing_state.get("known_failures", []),
            "read_files": existing_state.get("read_files", []),
            "background_tasks": existing_state.get("background_tasks", []),
            "impact_graph": existing_state.get("impact_graph", {}),
            "last_successful_action": existing_state.get("last_successful_action"),
            "next_action": "Execute formal task contract and verify acceptance criteria",
            "created_at": existing_state.get("created_at") or now,
            "last_updated": now,
            "formalized_at": existing_state.get("formalized_at") or now,
        })

        coverage_path = session_dir / "coverage.json"
        existing_coverage: dict = {}
        if coverage_path.is_file():
            try:
                loaded_cov = json.loads(coverage_path.read_text(encoding="utf-8"))
                if isinstance(loaded_cov, dict):
                    existing_coverage = loaded_cov
            except (OSError, json.JSONDecodeError):
                existing_coverage = {}
        coverage = {
            cid: existing_coverage.get(cid, "PENDING")
            for cid in new_criteria
        }

        # Preserve existing ledgers; only create them if missing.
        (session_dir / "evidence.jsonl").touch(exist_ok=True)
        (session_dir / "failures.jsonl").touch(exist_ok=True)
        _atomic_write_json(coverage_path, coverage)
        _atomic_write_json(state_path, state)
        _atomic_write_json(contract_path, promoted)

    return {
        "session_id": session_key,
        "session_dir": str(session_dir.resolve()),
        "mode": promoted.get("mode", "implement"),
        "provisional": False,
        "already_formalized": False,
        "changed": True,
        "criteria_count": len(promoted.get("acceptance_criteria", [])),
        "budget": promoted.get("budget", promoted.get("budget_profile", "balanced")),
        "delegation_policy": promoted.get("delegation_policy", "allowed"),
    }


def main():
    parser = argparse.ArgumentParser(description='Initialize or formalize a Gravitas session')
    parser.add_argument('--contract', help='Path to task contract JSON file')
    parser.add_argument('--task-id', help='Optional task ID (auto-generated if not provided)')
    parser.add_argument('--conversation-id', help='Antigravity conversation ID for isolated native-hook sessions')
    parser.add_argument('--session-dir', help='Target session directory under .gravitas/sessions')
    parser.add_argument('--workspace', help='Explicit workspace root containing .gravitas/sessions')
    parser.add_argument('--formalize', action='store_true',
                        help='Validate and promote a session to a formal (non-provisional) contract, preserving ledgers')
    parser.add_argument('--create', action='store_true',
                        help='Allow --formalize to create a new session directory if it does not already exist')
    parser.add_argument('--replace', action='store_true',
                        help='Allow --formalize to replace an already-formalized contract with a different one')
    parser.add_argument('--contract-json', help='Task contract as inline JSON string')
    args = parser.parse_args()

    # Load contract
    contract = {}
    try:
        if args.contract:
            with open(args.contract, encoding='utf-8') as f:
                contract = json.load(f)
        elif args.contract_json:
            contract = json.loads(args.contract_json)
        elif args.formalize:
            parser.error("--formalize requires --contract or --contract-json")
        else:
            # Minimal default contract
            contract = {
                'mode': 'implement',
                'objective': 'Task objective not specified',
                'acceptance_criteria': [],
                'budget': 'balanced'
            }
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        parser.error(f"could not load contract: {error}")

    if args.formalize:
        target_flags = [args.conversation_id is not None, args.session_dir is not None, args.task_id is not None]
        if sum(target_flags) != 1:
            parser.error("--formalize requires exactly one of --conversation-id, --session-dir, or --task-id")
        if args.contract is not None and args.contract_json is not None:
            parser.error("pass either --contract or --contract-json, not both")
        try:
            session_dir = resolve_formalize_target(
                workspace=args.workspace,
                session_dir=args.session_dir,
                conversation_id=args.conversation_id,
                task_id=args.task_id,
                create=args.create,
            )
            result = formalize_session(
                session_dir,
                contract,
                task_id=args.task_id,
                create=args.create,
                replace=args.replace,
            )
        except (OSError, ValueError) as error:
            parser.error(str(error))
        print(json.dumps(result, indent=2))
        return

    if args.workspace is not None or args.session_dir is not None or args.create or args.replace:
        parser.error("--workspace, --session-dir, --create, and --replace require --formalize")

    contract = validate_contract(contract, parser)

    # Determine task ID
    task_id = args.task_id or contract.get('task_id')
    if not task_id:
        obj_slug = contract.get('objective', 'task')[:30].lower()
        obj_slug = ''.join(c if c.isalnum() else '-' for c in obj_slug).strip('-')
        task_id = f"{obj_slug}-{date.today().isoformat()}"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", task_id) or task_id in {".", ".."}:
        parser.error("task ID must be 1-128 characters using letters, numbers, dot, underscore, or hyphen")

    # A host conversation wins over a caller-controlled task label. Store only its
    # digest-derived key on disk so logs do not retain the raw host identifier.
    session_key = conversation_key({'conversationId': args.conversation_id}) or task_id
    contract['session_key'] = session_key
    session_dir = Path('.gravitas') / 'sessions' / session_key
    session_dir.mkdir(parents=True, exist_ok=True)

    # Write contract.json
    with open(session_dir / 'contract.json', 'w', encoding='utf-8') as f:
        json.dump(contract, f, indent=2)

    # Write initial state.json
    initial_state = {
        'task_id': task_id,
        'session_key': session_key,
        'contract': './contract.json',
        'phase': 'recon',
        'completed_criteria': [],
        'pending_criteria': criterion_ids(contract),
        'files_touched': [],
        'known_failures': [],
        'read_files': [],
        'background_tasks': [],
        'impact_graph': {},
        'last_successful_action': None,
        'next_action': 'Begin reconnaissance',
        'created_at': datetime.now(timezone.utc).isoformat(),
        'last_updated': datetime.now(timezone.utc).isoformat()
    }
    with open(session_dir / 'state.json', 'w', encoding='utf-8') as f:
        json.dump(initial_state, f, indent=2)

    # Create empty ledgers
    (session_dir / 'evidence.jsonl').touch()
    (session_dir / 'failures.jsonl').touch()
    with open(session_dir / 'coverage.json', 'w', encoding='utf-8') as f:
        json.dump({criterion: 'PENDING' for criterion in criterion_ids(contract)}, f, indent=2)

    result = {
        'session_id': session_key,
        'session_dir': str(session_dir),
        'mode': contract.get('mode', 'implement'),
        'criteria_count': len(contract.get('acceptance_criteria', [])),
        'budget': contract.get('budget', 'balanced')
    }
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
