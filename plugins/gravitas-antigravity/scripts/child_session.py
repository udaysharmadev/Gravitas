#!/usr/bin/env python3
"""Scoped child (subagent) sessions for the Gravitas runtime.

Delegation is conditional and bounded: a child session derives its contract
from its parent, never the other way around.

Invariants enforced here (not just in prose):
1. Scope containment: every child ``allowed_write_scope`` entry must be
   inside (equal to or under) a parent scope entry. A read-only child
   delegates with an empty scope.
2. No mode escalation: a child of a read-only parent (answer, research,
   plan, review, security-review) cannot use a mutating mode (implement,
   debug, migration).
3. Criteria subset: delegated acceptance-criteria ids must exist in the
   parent contract. A mutating child must carry a non-empty scope so an
   empty list cannot silently mean "unrestricted".
4. Handoff before credit: a parent may only mark delegated criteria
   complete when the child session's own evidence shows fresh PASS for
   them. The parent stop gate blocks ``allow`` while registered children
   are incomplete. Handoff verifies the child's evidence chain, uses the
   registered criteria (never caller-selected criteria), and propagates
   child writes/validator passes into the parent ledger with attribution.

Antigravity subagents start in a fresh conversation before any tool call.
The spawn hook writes a pending contract plus a marker into the subagent
prompt; SessionStart (or the first hook fallback) claims it and creates the
child session. If the host drops the marker, the prompt digest is the
fallback match.

Violations raise ValueError (fail-closed at delegation time).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

from evidence_chain import (
    _thread_lock_for,
    append_evidence,
    file_lock,
    sha256,
    verify_with_anchor,
)
from gravitas_action import canonical_path
from gravitas_evidence import criterion_states
from gravitas_policy import MODES, MODE_ALIASES, READ_ONLY_MODES, normalize_mode, target_in_scope
from session_context import SESSION_ROOT, conversation_key, session_dir_for_payload

PENDING_ROOT = Path(".gravitas") / "pending-children"
CHILD_MARKER = re.compile(r"\[GRAVITAS-CHILD:([A-Za-z0-9._-]+)\]")
DEFAULT_CHILD_TIMEOUT_SECONDS = 1800
MAX_CHILD_TIMEOUT_SECONDS = 86400
TERMINAL_CHILD_STATUSES = frozenset({"complete", "cancelled", "timed_out"})


class ChildScopeConflict(ValueError):
    """An active sibling has overlapping or unknown write authority."""


def scopes_overlap(first: object, second: object) -> bool:
    """Conservatively compare canonical file and directory scope entries."""
    if not isinstance(first, list) or not isinstance(second, list):
        return True
    try:
        if any(not isinstance(item, str) or not item for item in first + second):
            return True
        roots = [Path.cwd().resolve()]
        return any(target_in_scope(a, [b], roots) or target_in_scope(b, [a], roots)
                   for a in first for b in second)
    except (OSError, ValueError, RuntimeError):
        return True

#: Roles whose work is advisory: they may inspect and report, but they do
#: not own parent acceptance criteria. Anything else is treated as an
#: implementation child and inherits the parent's mutating scope.
ADVISORY_HINTS = ("research", "browser", "investigat", "explore", "plan", "impact-auditor")


def parent_criterion_ids(contract: dict) -> list[str]:
    """Ids of the parent contract's acceptance criteria, in order."""
    ids = []
    for index, criterion in enumerate(contract.get("acceptance_criteria", []), 1):
        if isinstance(criterion, dict) and criterion.get("id"):
            ids.append(str(criterion["id"]))
        else:
            ids.append(f"AC{index}")
    return ids


def _scope_contains(parent_scope: list, child_entry: str, roots: list[Path]) -> bool:
    """True when child_entry is inside (or equal to) some parent entry."""
    try:
        child = canonical_path(child_entry, roots)
    except (OSError, ValueError):
        return False
    for entry in parent_scope:
        if not isinstance(entry, str) or not entry:
            continue
        try:
            parent = canonical_path(entry, roots)
        except (OSError, ValueError):
            continue
        if child == parent:
            return True
        try:
            child.relative_to(parent)
            return True
        except ValueError:
            continue
    return False


def intersect_scopes(parent_scope: list, requested_scope: list) -> list[str]:
    """Return the path-set intersection, retaining the narrower spelling."""
    if (not isinstance(parent_scope, list) or not isinstance(requested_scope, list)
            or any(not isinstance(item, str) or not item for item in parent_scope + requested_scope)):
        raise ValueError("child and parent scopes must contain non-empty path strings")
    roots = [Path.cwd().resolve()]
    intersection = []
    for requested in requested_scope:
        if _scope_contains(parent_scope, requested, roots):
            intersection.append(requested)
            continue
        intersection.extend(
            entry for entry in parent_scope
            if _scope_contains([requested], entry, roots)
        )
    result = []
    seen = set()
    for entry in intersection:
        canonical = canonical_path(entry, roots)
        if canonical not in seen:
            seen.add(canonical)
            result.append(entry)
    return result


def _validator_bindings(parent_contract: dict, criteria: list[str]) -> tuple[list[dict], dict[str, list[str]]]:
    """Select parent validators assigned to the delegated criterion subset."""
    raw_validators = parent_contract.get("validators", [])
    if not isinstance(raw_validators, list):
        raise ValueError("parent validators must be a list")
    by_id = {}
    for validator in raw_validators:
        if not isinstance(validator, dict) or not isinstance(validator.get("id"), str):
            continue
        identifier = validator["id"]
        if identifier in by_id:
            raise ValueError(f"parent validator {identifier!r} is duplicated")
        command = validator.get("command")
        if not isinstance(command, list) or not command or not all(isinstance(part, str) for part in command):
            continue
        assigned = validator.get("criterion_ids", [])
        if not isinstance(assigned, list) or any(not isinstance(item, str) for item in assigned):
            raise ValueError(f"parent validator {identifier!r} has invalid criterion_ids")
        by_id[identifier] = validator

    criterion_assignments = {}
    for criterion in parent_contract.get("acceptance_criteria", []):
        if not isinstance(criterion, dict) or not isinstance(criterion.get("id"), str):
            continue
        explicit = criterion.get("validators", [])
        if not isinstance(explicit, list) or any(not isinstance(item, str) for item in explicit):
            raise ValueError(f"parent criterion {criterion['id']!r} has invalid validators")
        mapped = [
            identifier for identifier, validator in by_id.items()
            if criterion["id"] in validator.get("criterion_ids", [])
        ]
        if explicit:
            unknown = set(explicit) - set(by_id)
            if unknown:
                raise ValueError(
                    f"parent criterion {criterion['id']!r} names undeclared validators: "
                    + ", ".join(sorted(unknown))
                )
            assigned = [identifier for identifier in explicit
                        if not by_id[identifier].get("criterion_ids")
                        or criterion["id"] in by_id[identifier].get("criterion_ids", [])]
        else:
            assigned = mapped
        criterion_assignments[criterion["id"]] = assigned

    selected = []
    for identifier, validator in by_id.items():
        relevant = [criterion for criterion in criteria
                    if identifier in criterion_assignments.get(criterion, [])]
        if relevant:
            copied = dict(validator)
            copied["criterion_ids"] = relevant
            selected.append(copied)
    return selected, criterion_assignments


def child_timeout_seconds(spec: dict) -> int:
    """Read a bounded child deadline from an Antigravity subagent spec."""
    value = spec.get("TimeoutSeconds", spec.get("timeout_seconds"))
    if value is None:
        return DEFAULT_CHILD_TIMEOUT_SECONDS
    if type(value) is not int or not 1 <= value <= MAX_CHILD_TIMEOUT_SECONDS:
        raise ValueError(f"child timeout_seconds must be an integer between 1 and {MAX_CHILD_TIMEOUT_SECONDS}")
    return value


def _deadline_expired(value: object, now: datetime | None = None) -> bool:
    if value is None:
        return False
    if not isinstance(value, str) or not value:
        return True
    try:
        deadline = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return True
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return deadline <= now


def derive_child_contract(
    parent_contract: dict,
    *,
    scope: list,
    criteria: list,
    mode: str,
    objective: str = "",
    parent_session: str = "",
    advisory: bool = False,
) -> dict:
    """Derive a validated child contract from its parent.

    Raises ValueError on scope escape, mode escalation, unknown criteria,
    an unusable parent contract, or a mutating child without a scope.
    """
    if not isinstance(parent_contract, dict):
        raise ValueError("parent contract must be a JSON object")
    parent_mode = normalize_mode(parent_contract.get("mode", "implement"))
    child_mode = normalize_mode(mode)
    if parent_mode in READ_ONLY_MODES and child_mode not in READ_ONLY_MODES:
        raise ValueError(
            f"mode escalation denied: read-only parent ({parent_mode}) "
            f"cannot delegate mutating mode ({child_mode})"
        )
    if not isinstance(scope, list):
        raise ValueError("child scope must be a list")
    if advisory:
        if child_mode not in READ_ONLY_MODES:
            raise ValueError("advisory child must use a read-only mode")
        if scope:
            raise ValueError("advisory child must delegate an empty scope")
        criteria = []
    else:
        if child_mode not in READ_ONLY_MODES and not scope:
            raise ValueError("mutating child requires a non-empty scope")
        if not isinstance(criteria, list) or not criteria:
            raise ValueError("child criteria must be a non-empty list of parent criterion ids")
    parent_scope = parent_contract.get("allowed_write_scope", [])
    if not isinstance(parent_scope, list) or any(
            not isinstance(entry, str) or not entry for entry in parent_scope):
        raise ValueError("parent allowed_write_scope must be a list of non-empty strings")
    parent_forbidden = parent_contract.get("forbidden_scope", [])
    if not isinstance(parent_forbidden, list) or any(
            not isinstance(entry, str) or not entry for entry in parent_forbidden):
        raise ValueError("parent forbidden_scope must be a list of non-empty strings")
    roots = [Path.cwd().resolve()]
    for entry in scope:
        if not isinstance(entry, str) or not entry:
            raise ValueError("child scope entries must be non-empty strings")
        if entry not in parent_scope and not _scope_contains(parent_scope, entry, roots):
            raise ValueError(f"child scope escapes parent scope: {entry!r}")
        if parent_forbidden and target_in_scope(entry, parent_forbidden, roots):
            raise ValueError(f"child scope is inside the parent forbidden scope: {entry!r}")
    available = parent_criterion_ids(parent_contract)
    for identifier in criteria:
        if identifier not in available:
            raise ValueError(f"child criterion {identifier!r} is not in the parent contract")
    parent_criteria = {
        str(item.get("id", f"AC{index}")): item
        for index, item in enumerate(parent_contract.get("acceptance_criteria", []), 1)
        if isinstance(item, dict)
    }
    validators, assignments = _validator_bindings(parent_contract, criteria)
    child_criteria = []
    for identifier in criteria:
        source = parent_criteria.get(identifier, {})
        child_criteria.append({
            "id": identifier,
            "statement": str(source.get("statement") or identifier),
            "validators": list(assignments.get(identifier, [])),
        })
    child = {
        "mode": child_mode,
        "objective": objective or f"Delegated work from parent session {parent_session or 'unknown'}",
        "acceptance_criteria": child_criteria,
        "allowed_write_scope": list(scope),
        "budget": parent_contract.get("budget", "balanced"),
        "parent_session": parent_session,
        "validators": validators,
        "required_validators": [
            identifier for identifier in parent_contract.get("required_validators", [])
            if any(item["id"] == identifier for item in validators)
        ],
        "optional_validators": [
            identifier for identifier in parent_contract.get("optional_validators", [])
            if any(item["id"] == identifier for item in validators)
        ],
    }
    if parent_forbidden:
        child["forbidden_scope"] = list(parent_forbidden)
    if advisory:
        child["advisory"] = True
    return child


def authority_digest(contract: dict) -> str:
    """Bind delegation authority, including the validator commands and gates."""
    return sha256({key: contract.get(key) for key in
                   ("mode", "allowed_write_scope", "acceptance_criteria", "advisory",
                    "forbidden_scope", "validators", "required_validators",
                    "optional_validators", "timeout_seconds")})


def _session_path(key: object) -> Path:
    if not isinstance(key, str) or key in ("", ".", "..") or Path(key).name != key or "\\" in key:
        raise ValueError("invalid parent session identifier")
    root = SESSION_ROOT.resolve()
    path = SESSION_ROOT / key
    if path.resolve().parent != root:
        raise ValueError("parent session escapes session root")
    return path


def validate_delegation(parent: dict, child: dict, parent_key: str) -> None:
    """Recheck a child's effective authority against the current parent."""
    if not isinstance(parent, dict) or not isinstance(child, dict):
        raise ValueError("delegation contracts must be objects")
    for contract in (parent, child):
        mode = contract.get("mode")
        if not isinstance(mode, str) or mode not in MODES and mode not in MODE_ALIASES:
            raise ValueError("delegation has an invalid mode")
    criteria = child.get("acceptance_criteria")
    if not isinstance(criteria, list) or any(
        not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]
        for item in criteria
    ):
        raise ValueError("child criteria are invalid")
    identifiers = [item["id"] for item in criteria]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("child criteria are duplicated")
    advisory = child.get("advisory", False)
    if type(advisory) is not bool or (advisory and identifiers):
        raise ValueError("advisory child criteria are invalid")
    child_scope = child.get("allowed_write_scope")
    if not isinstance(child_scope, list):
        raise ValueError("child scope must be a list")
    derived = derive_child_contract(
        parent,
        scope=child_scope,
        criteria=identifiers,
        mode=child["mode"],
        parent_session=parent_key,
        advisory=advisory,
    )
    if "timeout_seconds" in child:
        derived["timeout_seconds"] = child_timeout_seconds(
            {"timeout_seconds": child["timeout_seconds"]}
        )
    if (normalize_mode(child["mode"]) not in READ_ONLY_MODES
            and any(not criterion.get("validators") for criterion in derived["acceptance_criteria"])):
        raise ValueError("parent no longer assigns validators to every delegated criterion")
    if authority_digest(derived) != authority_digest(child):
        raise ValueError("child authority no longer matches the parent contract")


def validate_child_authority(session_dir: Path, contract: dict) -> None:
    """Verify every registered ancestor before a child can exercise authority."""
    visited = {session_dir.resolve()}
    while True:
        current_state = load_state(session_dir)
        if current_state.get("parent_session", "") != contract.get("parent_session", ""):
            raise ValueError("session parent association does not match its state")
        if not contract.get("parent_session"):
            return
        parent_key = contract["parent_session"]
        parent_dir = _session_path(parent_key)
        resolved = parent_dir.resolve()
        if resolved in visited:
            raise ValueError("delegation ancestry contains a cycle")
        visited.add(resolved)
        try:
            parent = json.loads((parent_dir / "contract.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError("parent contract is missing or invalid") from error
        validate_delegation(parent, contract, parent_key)
        state = load_state(parent_dir)
        children = state.get("child_sessions")
        matching = [item for item in children if isinstance(item, dict)
                    and item.get("key") == session_dir.name] if isinstance(children, list) else []
        if (len(matching) != 1 or matching[0].get("status") != "incomplete"
                or _deadline_expired(matching[0].get("expires_at"))
                or matching[0].get("authority_sha256") != authority_digest(contract)
                or matching[0].get("pending_key") != contract.get("child_key")
                or matching[0].get("criteria") != [item["id"] for item in contract["acceptance_criteria"]]):
            raise ValueError("child authority is not registered with its parent")
        if "scope" in matching[0] and matching[0]["scope"] != contract.get("allowed_write_scope"):
            raise ValueError("child scope differs from its parent registration")
        # Registrations can predate scope tracking, and symlinks can change
        # after registration. Recheck active siblings before each action.
        scope = contract.get("allowed_write_scope")
        if normalize_mode(contract["mode"]) not in READ_ONLY_MODES and scope:
            if not isinstance(children, list) or any(
                not isinstance(item, dict) or
                (item is not matching[0] and item.get("status") not in TERMINAL_CHILD_STATUSES
                 and scopes_overlap(scope, item.get("scope")))
                for item in children
            ):
                raise ChildScopeConflict("active sibling scope overlaps or is unknown")
        session_dir, contract = parent_dir, parent


# ---------------------------------------------------------------------------
# Spawn registration: the parent creates a pending child contract before the
# subagent conversation exists. The marker travels in the prompt.
# ---------------------------------------------------------------------------


def normalize_prompt(value: object) -> str:
    return " ".join(str(value or "").split())


def prompt_digest(value: object) -> str:
    return hashlib.sha256(normalize_prompt(value).encode("utf-8")).hexdigest()


_SUBAGENT_STRING_KEYS = (
    "TypeName", "typeName", "type_name", "Type", "type",
    "Role", "role", "Prompt", "prompt", "Model", "model", "Workspace", "workspace",
)


def _spec_type_name(spec: dict) -> str:
    return str(
        spec.get("TypeName") or spec.get("typeName")
        or spec.get("type_name") or spec.get("Type") or spec.get("type") or ""
    ).strip()


def _valid_spec_fields(item: object) -> bool:
    """Return True when a subagent spec has supported string fields and a prompt."""
    if not isinstance(item, dict):
        return False
    for key in _SUBAGENT_STRING_KEYS:
        if key in item and item[key] is not None and not isinstance(item[key], str):
            return False
    prompt = item.get("Prompt") if "Prompt" in item else item.get("prompt")
    return isinstance(prompt, str) and bool(prompt.strip()) and bool(_spec_role(item) or _spec_type_name(item))


def subagent_specs(args: object) -> list[dict]:
    """Extract current top-level and legacy Antigravity subagent argument shapes."""
    if not isinstance(args, dict):
        return []
    if "Subagents" in args or "subagents" in args:
        raw = args.get("Subagents", args.get("subagents"))
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (ValueError, TypeError):
                return []
        if isinstance(raw, dict):
            raw = [raw]
        if not isinstance(raw, list):
            return []
        return [item for item in raw if _valid_spec_fields(item)]
    return [args] if _valid_spec_fields(args) else []


def _spec_role(spec: dict) -> str:
    return str(
        spec.get("Role") or spec.get("role") or _spec_type_name(spec)
    ).strip()


def is_advisory_spec(spec: dict) -> bool:
    if spec.get("ReadOnly") is True or spec.get("read_only") is True:
        return True
    role = _spec_role(spec).lower()
    type_name = _spec_type_name(spec).lower()
    return any(hint in role or hint in type_name for hint in ADVISORY_HINTS)


def _default_parent_contract() -> dict:
    return {"mode": "research", "acceptance_criteria": [], "allowed_write_scope": []}


def plan_child_contract(
    parent_contract: dict,
    spec: dict,
    *,
    parent_session: str,
    index: int = 0,
) -> dict:
    """Build a child contract for one subagent spec, falling back to advisory.

    A child that cannot safely inherit mutation (read-only parent, empty
    parent scope, unknown mode) becomes a read-only advisory child rather
    than an unrestricted or contract-less session.
    """
    prompt = str(spec.get("Prompt") or spec.get("prompt") or "")
    role = _spec_role(spec)
    objective = prompt[:200] or f"Delegated child {index + 1}"
    advisory = is_advisory_spec(spec)
    if not isinstance(parent_contract, dict) or not parent_contract.get("acceptance_criteria"):
        parent_contract = _default_parent_contract()
        advisory = True

    if not advisory:
        parent_mode = normalize_mode(parent_contract.get("mode", "implement"))
        parent_scope = parent_contract.get("allowed_write_scope", [])
        if parent_mode in READ_ONLY_MODES or not isinstance(parent_scope, list) or not parent_scope:
            advisory = True

    contract: dict = {}
    if advisory:
        contract = derive_child_contract(
            parent_contract,
            scope=[],
            criteria=[],
            mode="research",
            objective=objective,
            parent_session=parent_session,
            advisory=True,
        )
        contract["delegation"] = "advisory"
    else:
        explicit = (
            spec.get("Criteria") or spec.get("criteria")
            or spec.get("CriterionIds") or spec.get("criterion_ids")
        )
        criteria = (
            [str(item) for item in explicit]
            if isinstance(explicit, list) and explicit
            else parent_criterion_ids(parent_contract)
        )
        parent_scope = parent_contract.get("allowed_write_scope", [])
        requested_scope = next((spec[key] for key in
                                ("AllowedWriteScope", "allowed_write_scope", "WriteScope", "write_scope")
                                if key in spec), None)
        child_scope = (list(parent_scope) if requested_scope is None
                       else intersect_scopes(parent_scope, requested_scope))
        if not child_scope:
            advisory = True
        else:
            contract = derive_child_contract(
                parent_contract,
                scope=child_scope,
                criteria=criteria,
                mode=normalize_mode(parent_contract.get("mode", "implement")),
                objective=objective,
                parent_session=parent_session,
            )
            if any(not item.get("validators") for item in contract["acceptance_criteria"]):
                advisory = True
            else:
                contract["delegation"] = "implementation"
    if advisory:
        contract = derive_child_contract(
            parent_contract,
            scope=[],
            criteria=[],
            mode="research",
            objective=objective,
            parent_session=parent_session,
            advisory=True,
        )
        contract["delegation"] = "advisory"
    contract["timeout_seconds"] = child_timeout_seconds(spec)
    contract["role"] = role[:200]
    contract["type_name"] = _spec_type_name(spec)[:200]
    model = spec.get("Model") if isinstance(spec.get("Model"), str) else spec.get("model")
    if isinstance(model, str) and model.strip():
        contract["model"] = model.strip()[:200]
    workspace = spec.get("Workspace") if isinstance(spec.get("Workspace"), str) else spec.get("workspace")
    if isinstance(workspace, str) and workspace.strip():
        contract["workspace"] = workspace.strip()[:200]
    return contract


def write_pending_child(
    parent_session_dir: Path,
    child_key: str,
    contract: dict,
    prompt: str,
) -> dict:
    """Persist a pending child contract before the child conversation exists."""
    PENDING_ROOT.mkdir(parents=True, exist_ok=True)
    created_at = datetime.now(timezone.utc)
    timeout_seconds = contract.get("timeout_seconds", DEFAULT_CHILD_TIMEOUT_SECONDS)
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= MAX_CHILD_TIMEOUT_SECONDS:
        raise ValueError("pending child has an invalid timeout_seconds")
    pending = {
        "child_key": child_key,
        "parent_session": parent_session_dir.name,
        "contract": contract,
        "prompt_sha256": prompt_digest(prompt),
        "marker": f"[GRAVITAS-CHILD:{child_key}]",
        "created_at": created_at.isoformat(),
        "expires_at": (created_at + timedelta(seconds=timeout_seconds)).isoformat(),
    }
    path = PENDING_ROOT / f"{child_key}.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(pending, indent=2), encoding="utf-8")
    os.replace(temporary, path)
    return pending


def register_pending_spawns(
    parent_session_dir: Path,
    parent_contract: dict,
    specs: list[dict],
) -> tuple[list[dict], list[dict]]:
    """Register one pending child per spec and return marker-bearing specs."""
    pending_records = []
    modified = []
    for index, spec in enumerate(specs):
        prompt = str(spec.get("Prompt") or spec.get("prompt") or "")
        expire_children(parent_session_dir)
        try:
            contract = plan_child_contract(
                parent_contract, spec, parent_session=parent_session_dir.name, index=index
            )
        except ValueError:
            contract = plan_child_contract(
                _default_parent_contract(),
                {"Role": _spec_role(spec), "Prompt": prompt, "ReadOnly": True},
                parent_session=parent_session_dir.name,
                index=index,
            )
        child_key = f"child-{uuid.uuid4().hex}"
        pending = write_pending_child(parent_session_dir, child_key, contract, prompt)
        conflict = False
        try:
            register_child(
                parent_session_dir,
                child_key,
                [item["id"] for item in contract.get("acceptance_criteria", [])],
                label=contract.get("role", ""),
                status="pending",
                authority=authority_digest(contract),
                scope=contract["allowed_write_scope"],
                expires_at=pending["expires_at"],
            )
        except ChildScopeConflict:
            conflict = True
            contract = plan_child_contract(
                parent_contract, {**spec, "ReadOnly": True}, parent_session=parent_session_dir.name, index=index
            )
            pending = write_pending_child(parent_session_dir, child_key, contract, prompt)
            register_child(parent_session_dir, child_key, [], label=contract.get("role", ""),
                           status="pending", authority=authority_digest(contract), scope=[],
                           expires_at=pending["expires_at"])
        marker = pending["marker"]
        updated = dict(spec)
        if marker not in prompt:
            notice = ("\n\nGravitas assigned read-only work because another active child has overlapping "
                      "or unknown write scope. Do not modify files; report the conflict to the parent."
                      if conflict else "")
            updated["Prompt"] = (prompt + notice + "\n\n" + marker).strip()
        else:
            updated["Prompt"] = prompt
        pending_records.append(pending)
        modified.append(updated)
    return pending_records, modified


def _load_pending(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


_SYSTEM_MESSAGE_BLOCK = re.compile(r"<SYSTEM_MESSAGE>(.*?)</SYSTEM_MESSAGE>", re.DOTALL)
_SYSTEM_MESSAGE_CONTENT = re.compile(
    r"\[Message\].*?\bcontent=(.*?)(?=\r?\n\[Message\]|\Z)",
    re.DOTALL,
)


def _resolve_transcript_path(payload: dict) -> Path | None:
    transcript = payload.get("transcriptPath") or payload.get("transcript_path")
    if isinstance(transcript, str) and transcript.strip():
        return Path(transcript.strip()).expanduser()
    artifact_dir = payload.get("artifactDirectoryPath") or payload.get("artifact_directory_path")
    if isinstance(artifact_dir, str) and artifact_dir.strip():
        return (
            Path(artifact_dir.strip()).expanduser()
            / ".system_generated"
            / "logs"
            / "transcript.jsonl"
        )
    return None


def _extract_system_message_candidates(content: str) -> list[str]:
    """Extract <SYSTEM_MESSAGE> bodies and inner [Message] ... content=... text."""
    results: list[str] = []
    blocks = [match.strip() for match in _SYSTEM_MESSAGE_BLOCK.findall(content) if match.strip()]
    if not blocks:
        stripped = (
            content.replace("<SYSTEM_MESSAGE>", "")
            .replace("</SYSTEM_MESSAGE>", "")
            .strip()
        )
        if stripped:
            blocks = [stripped]
    for body in blocks:
        results.append(body)
        for match in _SYSTEM_MESSAGE_CONTENT.finditer(body):
            inner = match.group(1).strip()
            if not inner:
                continue
            results.append(inner)
            if len(inner) >= 2 and inner[0] == inner[-1] and inner[0] in ('"', "'"):
                unquoted = None
                if inner[0] == '"':
                    try:
                        parsed = json.loads(inner)
                        if isinstance(parsed, str) and parsed.strip():
                            unquoted = parsed.strip()
                    except ValueError:
                        unquoted = None
                if unquoted is None:
                    unquoted = inner[1:-1].strip()
                if unquoted:
                    results.append(unquoted)
    return results


def _prompt_candidates(payload: dict) -> list[str]:
    """Prompts that may identify the child, including the transcript fallback.

    Antigravity puts the subagent prompt in ``lastUserInput`` and in the first
    USER_EXPLICIT or SYSTEM_MESSAGE transcript record. Trying both keeps
    marker/hash matching working across host versions and payload shapes.
    """
    candidates = []
    for key in ("lastUserInput", "last_user_input", "prompt"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            candidates.append(value)
    transcript_path = _resolve_transcript_path(payload)
    if transcript_path is not None:
        try:
            with open(transcript_path, encoding="utf-8", errors="replace") as handle:
                for _ in range(8):
                    line = handle.readline()
                    if not line:
                        break
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(entry, dict):
                        continue
                    source = entry.get("source")
                    if source == "MODEL":
                        continue
                    content = entry.get("content")
                    if source in ("USER_EXPLICIT", "USER_INPUT", "USER"):
                        if isinstance(content, str) and content.strip():
                            candidates.append(
                                content.replace("<USER_REQUEST>", "")
                                .replace("</USER_REQUEST>", "")
                                .strip()
                            )
                            break
                    elif source == "SYSTEM" or entry.get("type") == "SYSTEM_MESSAGE":
                        if isinstance(content, str) and content.strip():
                            candidates.extend(_extract_system_message_candidates(content))
        except OSError:
            pass
    unique = []
    for value in candidates:
        if value not in unique:
            unique.append(value)
    return unique


def has_child_marker(payload: object) -> bool:
    """Detect a child marker even when its grant is missing, expired, or revoked."""
    if not isinstance(payload, dict):
        return False
    return any("[GRAVITAS-CHILD" in text for text in _prompt_candidates(payload))


def find_pending_child(payload: object) -> tuple[dict, Path] | None:
    """Find the pending child matching a hook payload, marker first."""
    if not isinstance(payload, dict):
        return None
    prompts = _prompt_candidates(payload)
    for text in prompts:
        match = CHILD_MARKER.search(text)
        if match:
            path = PENDING_ROOT / f"{match.group(1)}.json"
            pending = _load_pending(path)
            if pending and pending.get("child_key") == match.group(1):
                return pending, path
    if not PENDING_ROOT.is_dir():
        return None
    paths = sorted(
        PENDING_ROOT.glob("child-*.json"),
        key=lambda item: item.stat().st_mtime if item.exists() else 0,
    )
    for text in prompts:
        digest = prompt_digest(text)
        matches = []
        for path in paths:
            pending = _load_pending(path)
            if (pending and pending.get("prompt_sha256") == digest
                    and pending.get("child_key") == path.stem):
                matches.append((pending, path))
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            return None
    return None


def _write_child_session(session_dir: Path, contract: dict, pending: dict) -> None:
    session_dir.mkdir(parents=True, exist_ok=True)
    contract = dict(contract)
    contract["session_key"] = session_dir.name
    contract["parent_session"] = pending.get("parent_session", "")
    contract["child_key"] = pending.get("child_key", "")
    criteria = [
        item.get("id") if isinstance(item, dict) else f"AC{index}"
        for index, item in enumerate(contract.get("acceptance_criteria", []), 1)
    ]
    now = datetime.now(timezone.utc).isoformat()
    state = {
        "task_id": session_dir.name,
        "session_key": session_dir.name,
        "contract": "./contract.json",
        "phase": "recon",
        "completed_criteria": [],
        "pending_criteria": criteria,
        "files_touched": [],
        "known_failures": [],
        "read_files": [],
        "background_tasks": [],
        "impact_graph": {},
        "last_successful_action": None,
        "next_action": "Begin delegated work",
        "parent_session": pending.get("parent_session", ""),
        "child_key": pending.get("child_key", ""),
        "created_at": now,
        "last_updated": now,
    }
    (session_dir / "state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")
    (session_dir / "evidence.jsonl").touch()
    (session_dir / "failures.jsonl").touch()
    (session_dir / "coverage.json").write_text(
        json.dumps({criterion: "PENDING" for criterion in criteria}, indent=2) + "\n",
        encoding="utf-8",
    )
    # The contract is the initialization marker used by other hooks. Publish
    # it only after the child's supporting state is present.
    temporary = session_dir / "contract.tmp"
    temporary.write_text(json.dumps(contract, indent=2), encoding="utf-8")
    os.replace(temporary, session_dir / "contract.json")


def _can_upgrade_provisional_session(session_dir: Path) -> bool:
    """True only when the root provisional session has no mutation evidence."""
    contract_path = session_dir / "contract.json"
    if not contract_path.is_file():
        return False
    try:
        data = json.loads(contract_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if (not isinstance(data, dict) or data.get("provisional") is not True
            or data.get("parent_session") or data.get("child_key")):
        return False
    return not any(
        entry.get("source") in ("write", "validator", "reproducer")
        for entry in load_evidence(session_dir)
    )


def claim_pending_child(payload: object) -> Path | None:
    """Create the child session for a matching pending spawn, if any.

    If Antigravity ran SessionStart before lastUserInput/transcript was
    available, bootstrap_root_session may have written a provisional contract.
    Allow a matching pending spawn to replace only that provisional contract so
    the child is still bound to its parent's restricted authority and handoff.
    """
    if not isinstance(payload, dict):
        return None
    existing = session_dir_for_payload(payload)
    if existing and (existing / "contract.json").exists():
        if not _can_upgrade_provisional_session(existing):
            return existing
    found = find_pending_child(payload)
    if found is None:
        # A concurrent hook can finish formalizing this session while pending
        # child discovery runs. Return that completed contract, but never
        # surface a still-provisional root as a claimed child session.
        if existing and (existing / "contract.json").exists():
            if not _can_upgrade_provisional_session(existing):
                return existing
        return None
    pending, pending_path = found
    session_key = conversation_key(payload) or pending.get("child_key")
    if not isinstance(session_key, str) or not session_key:
        return None
    session_dir = SESSION_ROOT / session_key
    contract = pending.get("contract")
    if not isinstance(contract, dict):
        return None
    parent_session = pending.get("parent_session")
    if not isinstance(parent_session, str) or not parent_session:
        raise ValueError("pending child has no parent session")
    parent_dir = _session_path(parent_session)
    if not parent_dir.is_dir():
        raise ValueError("pending child's parent session is missing")
    expire_children(parent_dir)
    parent_state = load_state(parent_dir)
    registrations = parent_state.get("child_sessions", [])
    registration = next((item for item in registrations if isinstance(item, dict)
                         and (item.get("key") == pending.get("child_key")
                              or item.get("pending_key") == pending.get("child_key"))), None) \
        if isinstance(registrations, list) else None
    if (registration is None or registration.get("status") not in ("pending", "incomplete")
            or _deadline_expired(pending.get("expires_at"))):
        _remove_pending(parent_dir, pending.get("child_key"))
        return None
    try:
        parent_contract = json.loads((parent_dir / "contract.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError("parent contract is missing or invalid") from error
    validate_delegation(parent_contract, contract, parent_session)
    validate_child_authority(parent_dir, parent_contract)
    criteria = [
        item["id"] for item in contract.get("acceptance_criteria", [])
        if isinstance(item, dict) and item.get("id")
    ]
    session_dir.mkdir(parents=True, exist_ok=True)
    with state_lock(session_dir):
        if not (session_dir / "contract.json").exists() or _can_upgrade_provisional_session(session_dir):
            # Claim parent authority first. If creation fails, the parent
            # remains blocked and a later claim can retry.
            claim_child(parent_dir, pending.get("child_key", ""), session_key, criteria,
                        authority=authority_digest(contract))
            _write_child_session(session_dir, contract, pending)
    try:
        pending_path.unlink()
    except OSError:
        pass
    return session_dir


def load_state(session_dir: Path) -> dict:
    state_path = session_dir / "state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError("session state is missing or invalid") from error
    if not isinstance(state, dict):
        raise ValueError("session state must be an object")
    return state


def save_state(session_dir: Path, state: dict) -> None:
    state_path = session_dir / "state.json"
    temporary = state_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(temporary, state_path)


@contextmanager
def state_lock(session_dir: Path):
    """Serialize state read-modify-write transactions across threads and hook processes."""
    with file_lock(session_dir / ".state.lock"):
        yield


def locked_parent_state(function):
    @wraps(function)
    def locked(parent_session_dir, *args, **kwargs):
        with state_lock(parent_session_dir):
            return function(parent_session_dir, *args, **kwargs)
    return locked


def _pending_root_for(parent_session_dir: Path) -> Path:
    if PENDING_ROOT.is_absolute():
        return PENDING_ROOT
    try:
        workspace_root = parent_session_dir.parents[2]
    except IndexError:
        workspace_root = Path.cwd()
    return workspace_root / PENDING_ROOT


def _remove_pending(parent_session_dir: Path, key: object) -> None:
    if not isinstance(key, str) or not key or Path(key).name != key or "\\" in key:
        return
    try:
        (_pending_root_for(parent_session_dir) / f"{key}.json").unlink()
    except OSError:
        pass


@locked_parent_state
def expire_children(parent_session_dir: Path, *, now: datetime | None = None) -> list[str]:
    """Revoke expired delegations and remove their unclaimed spawn records."""
    state = load_state(parent_session_dir)
    children = state.get("child_sessions", [])
    if not isinstance(children, list):
        raise ValueError("child session state is invalid")
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    expired = []
    for child in children:
        if not isinstance(child, dict):
            raise ValueError("child session state is invalid")
        if child.get("status") in TERMINAL_CHILD_STATUSES:
            continue
        if _deadline_expired(child.get("expires_at"), now):
            child["status"] = "timed_out"
            child["timed_out_at"] = now.isoformat()
            child["terminal_reason"] = "delegation deadline expired"
            expired.append(str(child.get("pending_key") or child.get("key") or ""))
    if expired:
        save_state(parent_session_dir, state)
        for key in expired:
            _remove_pending(parent_session_dir, key)
    return expired


@locked_parent_state
def cancel_children(
    parent_session_dir: Path,
    *,
    child_key: str | None = None,
    reason: str = "parent cancelled delegated work",
) -> list[str]:
    """Revoke active child authority; this does not stop host-owned processes."""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("cancellation reason must be a non-empty string")
    state = load_state(parent_session_dir)
    children = state.get("child_sessions", [])
    if not isinstance(children, list):
        raise ValueError("child session state is invalid")
    now = datetime.now(timezone.utc).isoformat()
    cancelled = []
    pending_keys = []
    for child in children:
        if not isinstance(child, dict):
            raise ValueError("child session state is invalid")
        if child.get("status") in TERMINAL_CHILD_STATUSES:
            continue
        if child_key is not None and child_key not in (child.get("key"), child.get("pending_key")):
            continue
        child["status"] = "cancelled"
        child["cancelled_at"] = now
        child["terminal_reason"] = reason.strip()[:500]
        cancelled.append(str(child.get("key", "")))
        pending_keys.append(str(child.get("pending_key") or child.get("key") or ""))
    if child_key is not None and not cancelled:
        raise ValueError(f"no active child registration matches {child_key!r}")
    if cancelled:
        save_state(parent_session_dir, state)
        for key in pending_keys:
            _remove_pending(parent_session_dir, key)
    return cancelled


@locked_parent_state
def register_child(
    parent_session_dir: Path,
    child_key: str,
    criteria: list,
    *,
    label: str = "",
    status: str = "incomplete",
    authority: str | None = None,
    scope: list | None = None,
    expires_at: str | None = None,
) -> dict:
    """Record a delegated child in the parent state. Child starts incomplete."""
    state = load_state(parent_session_dir)
    children = state.get("child_sessions")
    if children is None and "child_sessions" not in state:
        children = []
        state["child_sessions"] = children
    elif not isinstance(children, list):
        raise ValueError("child session state is invalid")
    if any(isinstance(item, dict) and item.get("key") == child_key for item in children):
        raise ValueError(f"child session {child_key!r} is already registered")
    if scope is not None:
        if not isinstance(scope, list) or any(not isinstance(item, str) or not item for item in scope):
            raise ValueError("child scope must contain non-empty path strings")
        if scope and any(not isinstance(item, dict) or
                         (item.get("status") not in TERMINAL_CHILD_STATUSES
                          and scopes_overlap(scope, item.get("scope")))
                         for item in children):
            raise ChildScopeConflict("active child scope overlaps or is unknown")
    children.append({
        "key": child_key,
        "criteria": list(criteria),
        "status": status,
        "label": label,
        **({"expires_at": expires_at} if expires_at is not None else {}),
        **({"scope": list(scope)} if scope is not None else {}),
        **({"authority_sha256": authority} if authority is not None else {}),
    })
    save_state(parent_session_dir, state)
    return state


@locked_parent_state
def claim_child(
    parent_session_dir: Path,
    pending_key: str,
    actual_key: str,
    criteria: list,
    *,
    authority: str | None = None,
) -> dict:
    """Replace a pending spawn key with the child conversation's session key."""
    state = load_state(parent_session_dir)
    children = state.get("child_sessions")
    if children is None and "child_sessions" not in state:
        children = []
        state["child_sessions"] = children
    elif not isinstance(children, list):
        raise ValueError("child session state is invalid")
    registered = next(
        (item for item in children
         if isinstance(item, dict) and item.get("key") == pending_key),
        None,
    )
    actual = next(
        (item for item in children
         if isinstance(item, dict) and item.get("key") == actual_key),
        None,
    )
    if registered is not None:
        if actual is not None and actual is not registered:
            raise ValueError("child conversation is already registered")
        if registered.get("criteria") != list(criteria):
            raise ValueError("child criteria differ from the parent registration")
        if registered.get("authority_sha256") != authority:
            raise ValueError("child authority differs from the parent registration")
        registered["pending_key"] = pending_key
        registered["key"] = actual_key
        registered["status"] = "incomplete"
    elif (actual is None or actual.get("pending_key") != pending_key
          or actual.get("criteria") != list(criteria) or actual.get("authority_sha256") != authority):
        raise ValueError("pending child is not registered with matching criteria")
    save_state(parent_session_dir, state)
    return state


def load_evidence(session_dir: Path) -> list:
    evidence_path = session_dir / "evidence.jsonl"
    if not evidence_path.exists():
        return []
    entries = []
    for line in evidence_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def _propagate_child_evidence(
    parent_session_dir: Path,
    child_session_dir: Path,
    child_contract: dict,
    criteria: list,
) -> None:
    """Copy child writes and supporting validator results into the parent ledger.

    Writes keep their original timestamps so a parent PASS recorded before
    the child wrote is treated as stale. A child's contract differs from the
    parent's: its validator results support, but cannot satisfy, parent criteria.
    """
    parent_evidence = load_evidence(parent_session_dir)
    already = {
        entry.get("child_event_hash")
        for entry in parent_evidence
        if isinstance(entry, dict) and entry.get("child_event_hash")
    }
    child_evidence = load_evidence(child_session_dir)
    states = criterion_states(child_contract, child_evidence)
    passing = {
        identifier for identifier, info in states.items()
        if info.get("status") == "PASS"
    }
    delegated = set(criteria) & passing
    for entry in child_evidence:
        if not isinstance(entry, dict):
            continue
        source = entry.get("source")
        child_event_hash = entry.get("event_hash")
        if child_event_hash and child_event_hash in already:
            continue
        if source == "write":
            copied = {
                "source": "write",
                "file": entry.get("file"),
                "timestamp": entry.get("timestamp"),
                "child_session": child_session_dir.name,
            }
            if isinstance(entry.get("command"), str):
                copied["command"] = entry["command"]
        elif source == "validator" and delegated:
            if entry.get("verdict") != "PASS":
                continue
            entry_criteria = set(entry.get("criterion_ids", []) or [])
            if not entry_criteria & delegated:
                continue
            copied = {
                key: entry.get(key)
                for key in (
                    "source", "validator_id", "criterion_ids", "verdict",
                    "exit_code", "command", "timestamp",
                )
            }
            # A child execution can mention additional criteria, but the
            # parent authorized this delegation to cover only this subset.
            copied["criterion_ids"] = [
                identifier for identifier in entry.get("criterion_ids", [])
                if identifier in delegated
            ]
            copied["source"] = "static_analysis"
            copied["evidence"] = "verified child validator result; parent validation required"
            copied["child_session"] = child_session_dir.name
        else:
            continue
        if child_event_hash:
            copied["child_event_hash"] = child_event_hash
        try:
            append_evidence(parent_session_dir, copied)
        except (OSError, ValueError) as error:
            raise ValueError(f"child evidence could not be propagated: {error}") from error


@locked_parent_state
def complete_child_handoff(
    parent_session_dir: Path,
    child_session_dir: Path,
    criteria: list | None = None,
) -> dict:
    """Mark a child complete only when the child's own evidence covers criteria.

    The registered delegation criteria are authoritative. Passing a different
    list is rejected so a caller cannot hand off an empty or narrower set.
    Child writes and passing validators are propagated into the parent ledger
    after the child's chain has been verified.
    """
    contract_path = child_session_dir / "contract.json"
    try:
        child_contract = json.loads(contract_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"child contract unreadable: {error}") from error
    if not isinstance(child_contract, dict):
        raise ValueError("child contract must be a JSON object")

    state = load_state(parent_session_dir)
    children = state.get("child_sessions")
    registered = None
    if isinstance(children, list):
        registered = next(
            (item for item in children
             if isinstance(item, dict) and item.get("key") == child_session_dir.name),
            None,
        )
    if registered is None:
        raise ValueError(f"child session {child_session_dir.name!r} is not registered with this parent")

    registered_criteria = [str(item) for item in registered.get("criteria", [])]
    if criteria is not None and sorted(str(item) for item in criteria) != sorted(registered_criteria):
        raise ValueError("handoff criteria must match the registered delegation")

    parent_session = child_contract.get("parent_session")
    if parent_session != parent_session_dir.name:
        raise ValueError("child contract belongs to a different parent")
    if _session_path(parent_session).resolve() != parent_session_dir.resolve():
        raise ValueError("child parent is outside the active session root")
    validate_child_authority(child_session_dir, child_contract)

    valid, reason = verify_with_anchor(child_session_dir)
    if not valid:
        raise ValueError(f"child evidence chain invalid: {reason}")

    states = criterion_states(child_contract, load_evidence(child_session_dir))
    uncovered = [
        identifier for identifier in registered_criteria
        if states.get(identifier, {}).get("status") != "PASS"
    ]
    if uncovered:
        raise ValueError(f"child has no fresh PASS for: {', '.join(uncovered)}")

    _propagate_child_evidence(
        parent_session_dir, child_session_dir, child_contract, registered_criteria
    )
    registered["status"] = "complete"
    save_state(parent_session_dir, state)
    return state


def incomplete_children(parent_session_dir: Path) -> list:
    """Keys of registered children not yet handed off as complete."""
    state = load_state(parent_session_dir)
    children = state.get("child_sessions")
    if children is None and "child_sessions" not in state:
        return []
    if not isinstance(children, list) or any(
        not isinstance(item, dict) or not isinstance(item.get("key"), str) or not item["key"]
        or not isinstance(item.get("status"), str) or not item["status"]
        for item in children
    ):
        raise ValueError("child session state is invalid")
    return [
        str(item.get("key")) for item in children
        if isinstance(item, dict) and item.get("status") not in TERMINAL_CHILD_STATUSES and item.get("key")
    ]
