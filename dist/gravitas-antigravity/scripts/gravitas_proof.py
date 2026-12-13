"""Redacted, evidence-bound completion receipts for Gravitas sessions."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from functools import lru_cache
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

from evidence_chain import canonical_json, resolution_records, sha256, verify_with_anchor
from gravitas_evidence import (
    criterion_states,
    declared_validator_pass,
    is_fresh,
    latest_validator_results,
    matches_contract,
    owned_validator_pass,
)
from stop_gate import active_failures, load_failures
from validator_runner import git_snapshot


RECEIPT_VERSION = 1
SECRET_PATTERNS = (
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)([^\s,;]+)"), r"\1[REDACTED]"),
    (re.compile(r"\b(?:sk|rk|pk|ghp|github_pat)_[A-Za-z0-9_-]{8,}\b"), "[REDACTED_SECRET]"),
    (re.compile(r"(?i)\b([A-Z][A-Z0-9_]*(?:TOKEN|SECRET|API_KEY|PASSWORD)\s*[:=]\s*)([^\s,;]+)"), r"\1[REDACTED]"),
)
PRIVATE_PATH = re.compile(r"(?<![A-Za-z0-9])/(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+|(?<![A-Za-z0-9])[A-Za-z]:\\[^\s,;]+")
EVIDENCE_SOURCES = frozenset({
    "test_run", "lint", "type_check", "build", "diff", "static_analysis",
    "validator", "self_review", "read", "write", "reproducer", "failure_resolution",
})
RECEIPT_DATE_TIME = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)


def _valid_receipt_datetime(value: str) -> bool:
    if not RECEIPT_DATE_TIME.fullmatch(value):
        return False
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


@lru_cache(maxsize=1)
def _receipt_validator():
    try:
        import jsonschema
    except ImportError as error:
        raise RuntimeError("jsonschema is required to validate completion receipts") from error

    adjacent = Path(__file__).resolve().with_name("completion-receipt.schema.json")
    installed = Path(__file__).resolve().parents[3] / "schemas" / "completion-receipt.schema.json"
    schema_path = next((path for path in (adjacent, installed) if path.is_file()), None)
    if schema_path is None:
        raise RuntimeError("completion-receipt.schema.json is unavailable")
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        return jsonschema.Draft7Validator(
            schema, format_checker=jsonschema.FormatChecker(),
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, jsonschema.SchemaError) as error:
        raise RuntimeError("completion-receipt.schema.json is invalid or unreadable") from error


def validate_receipt(receipt: dict) -> dict:
    """Validate a receipt against the published schema, failing closed."""
    validator = _receipt_validator()
    errors = sorted(
        validator.iter_errors(receipt),
        key=lambda error: (tuple(map(str, error.absolute_path)), error.message),
    )
    if errors:
        error = errors[0]
        location = ".".join(map(str, error.absolute_path)) or "<root>"
        raise ValueError(f"completion receipt schema violation at {location}: {error.message}")
    if not _valid_receipt_datetime(receipt["generated_at"]):
        raise ValueError(
            "completion receipt schema violation at generated_at: must be a valid RFC 3339 date-time"
        )
    return receipt


def _redact(value: object, limit: int = 256) -> str:
    text = str(value)
    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    text = PRIVATE_PATH.sub("[REDACTED_PATH]", text)
    return text[:limit]


def _read_json(path: Path) -> tuple[dict | None, bytes | None, str | None]:
    try:
        raw = path.read_bytes()
        value = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, None, "unreadable_or_invalid_json"
    if not isinstance(value, dict):
        return None, raw, "json_is_not_an_object"
    return value, raw, None


def _read_jsonl(path: Path) -> tuple[list[dict], str | None]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        if not path.exists():
            return [], None
        return [], "unreadable_ledger"
    entries = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            return [], f"invalid_json_line_{number}"
        if not isinstance(entry, dict):
            return [], f"non_object_line_{number}"
        entries.append(entry)
    return entries, None


def _file_sha256(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(131072), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _version() -> str:
    try:
        return metadata.version("gravitas-agent-runtime")
    except metadata.PackageNotFoundError:
        project = Path(__file__).resolve().parents[3] / "pyproject.toml"
        try:
            match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', project.read_text(encoding="utf-8"))
            return match.group(1) if match else "unknown"
        except OSError:
            return "unknown"


def _repo_root(cwd: Path) -> Path | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=cwd,
            capture_output=True, check=False, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    try:
        return Path(result.stdout.decode("utf-8").strip()).resolve()
    except (UnicodeDecodeError, OSError):
        return None


def _latest_session(cwd: Path) -> Path | None:
    directory = cwd / ".gravitas" / "sessions"
    try:
        return max((path for path in directory.iterdir() if path.is_dir()), key=lambda path: path.stat().st_mtime)
    except (OSError, ValueError):
        return None


def build_receipt(session_dir: Path, cwd: Path | None = None) -> dict:
    """Build an exportable receipt, including fail-closed uncertainty states."""
    session_dir = session_dir.resolve()
    cwd = (cwd or Path.cwd()).resolve()
    contract, contract_raw, contract_error = _read_json(session_dir / "contract.json")
    if contract is None:
        contract = {}
    evidence, evidence_parse_error = _read_jsonl(session_dir / "evidence.jsonl")
    failures, failure_parse_error = _read_jsonl(session_dir / "failures.jsonl")
    try:
        chain_valid, _ = verify_with_anchor(session_dir)
    except (OSError, ValueError):
        chain_valid = False
    evidence_valid = chain_valid and evidence_parse_error is None
    if not evidence_valid:
        evidence = []

    snapshot = git_snapshot(cwd)
    root = _repo_root(cwd)
    latest = latest_validator_results(evidence)
    snapshot_cache = {}
    try:
        states = criterion_states(contract, evidence, snapshot_cache)
    except (KeyError, TypeError, ValueError, OSError):
        states = {}
        contract_error = contract_error or "invalid_contract_structure"

    criteria = [
        {
            "id": _redact(identifier),
            "status": info.get("status", "UNVERIFIABLE"),
            "fresh": bool(info.get("fresh", False)),
            "stale_owned_count": int(info.get("stale_owned", 0) or 0),
        }
        for identifier, info in states.items()
    ]
    validators = contract.get("validators", [])
    validators_by_id = {
        item["id"]: item for item in validators
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    } if isinstance(validators, list) else {}
    required = contract.get("required_validators", [])
    if not isinstance(required, list):
        required = []
        contract_error = contract_error or "invalid_required_validators"
    required = sorted({_redact(value) for value in required if isinstance(value, str)})

    validator_outcomes = []
    for identifier, entry in sorted(latest.items()):
        try:
            fresh = is_fresh(entry, evidence, snapshot_cache)
            binding_valid = matches_contract(entry, contract)
        except (KeyError, TypeError, ValueError, OSError):
            fresh, binding_valid = False, False
        validator_outcomes.append({
            "validator_id": _redact(identifier),
            "verdict": _redact(entry.get("verdict", "UNKNOWN")),
            "exit_code": entry.get("exit_code") if type(entry.get("exit_code")) is int else None,
            "fresh": bool(fresh),
            "contract_bound": bool(binding_valid),
            "event_sha256": entry.get("event_hash") if isinstance(entry.get("event_hash"), str) else None,
            "command_sha256": entry.get("command_sha256") if isinstance(entry.get("command_sha256"), str) else None,
        })
    outcome_by_id = {item["validator_id"]: item for item in validator_outcomes}

    required_outcomes = []
    for identifier in required:
        outcome = outcome_by_id.get(identifier)
        required_outcomes.append({"validator_id": identifier, **(outcome or {
            "verdict": "MISSING", "exit_code": None, "fresh": False,
            "contract_bound": False, "event_sha256": None, "command_sha256": None,
        })})

    if evidence_valid:
        resolutions = resolution_records(evidence)
        unresolved = active_failures(failures, resolutions)
    else:
        unresolved = failures
    unresolved_failures = {
        "count": len(unresolved),
        "fingerprint_sha256": sorted({
            sha256({"fingerprint": str(item.get("fingerprint", "unkeyed"))})
            for item in unresolved if isinstance(item, dict)
        }),
    }
    denials = [entry for entry in evidence if (
        entry.get("decision") == "deny"
        or entry.get("policy_decision") == "deny"
        or entry.get("source") == "policy_denial"
    )]
    observed_sources = sorted({
        entry["source"] for entry in evidence
        if entry.get("source") in EVIDENCE_SOURCES
    })
    host = contract.get("host") if isinstance(contract.get("host"), str) else None
    host_basis = "contract_declared" if host else "unknown"
    if not host:
        if any("opencode_session_id" in entry for entry in evidence):
            host, host_basis = "opencode", "observed_evidence"
        elif any("native_operation_id" in entry or "mutation_kind" in entry for entry in evidence):
            host, host_basis = "antigravity", "observed_evidence"
        else:
            host = "unknown"

    explicitly_blocked = any(item["status"] in ("BLOCKED", "FAIL") for item in criteria)
    explicitly_unverifiable = any(item["status"] == "UNVERIFIABLE" for item in criteria)
    latest_blocked = any(
        item["fresh"] and item["contract_bound"] and item["verdict"] in ("FAIL", "BLOCKED")
        for item in validator_outcomes
    )
    latest_unverifiable = any(
        item["fresh"] and item["verdict"] == "UNVERIFIABLE" for item in validator_outcomes
    )
    required_pass = all(
        item["verdict"] == "PASS" and item["exit_code"] == 0
        and item["fresh"] and item["contract_bound"]
        for item in required_outcomes
    )
    all_criteria_pass = bool(criteria) and all(
        item["status"] == "PASS" and item["fresh"] for item in criteria
    )
    repo_captured = snapshot.get("git_snapshot_status") == "captured" and root is not None
    if (not evidence_valid or contract_error or failure_parse_error
            or snapshot.get("git_snapshot_status") in ("unavailable", "not_git")):
        status = "UNVERIFIED"
    elif explicitly_unverifiable or latest_unverifiable:
        status = "UNVERIFIED"
    elif explicitly_blocked or latest_blocked or unresolved_failures["count"]:
        status = "BLOCKED"
    elif all_criteria_pass and required_pass:
        status = "VERIFIED"
    else:
        status = "INCOMPLETE"

    contract_identity = sha256(contract) if contract_raw is not None else None
    repository_identity = sha256({"local_root": str(root)}) if root else None
    diff_identity = snapshot.get("working_tree_sha256") if repo_captured else None
    policy_denials = {
        "observed_count": len(denials),
        "event_sha256": sorted({entry["event_hash"] for entry in denials
                                 if isinstance(entry.get("event_hash"), str)}),
        "coverage": "persisted_session_evidence_only",
    }
    basis = {
        "session_id": _redact(contract.get("session_key", session_dir.name)),
        "task_id": _redact(contract.get("task_id", session_dir.name)),
        "status": status,
        "contract_identity": contract_identity,
        "evidence_head": evidence[-1].get("event_hash") if evidence and isinstance(evidence[-1].get("event_hash"), str) else None,
        "evidence_valid": evidence_valid,
        "failures_file_sha256": _file_sha256(session_dir / "failures.jsonl"),
        "criteria": criteria,
        "required_validators": required_outcomes,
        "latest_validators": validator_outcomes,
        "unresolved_failures": unresolved_failures,
        "policy_denials": policy_denials,
        "repository_identity": repository_identity,
        "head": snapshot.get("git_head") if repo_captured else None,
        "diff_identity": diff_identity,
        "snapshot_status": snapshot.get("git_snapshot_status"),
    }
    receipt = {
        "receipt_version": RECEIPT_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "task_id": basis["task_id"],
        "session_id": basis["session_id"],
        "gravitas_version": _version(),
        "host": {"name": _redact(host), "basis": host_basis},
        "observed_capabilities": {
            "anchored_evidence": bool(evidence_valid and evidence),
            "owned_validator_records": bool(validator_outcomes),
            "repository_snapshot": repo_captured,
            "observed_evidence_sources": observed_sources,
        },
        "contract_identity": {"sha256": contract_identity},
        "repository_identity": {
            "local_checkout_sha256": repository_identity,
            "head": basis["head"],
        },
        "diff_identity": {
            "working_tree_sha256": diff_identity,
            "basis": "Git index and unignored worktree snapshot; not a patch file",
        },
        "criteria": criteria,
        "required_validators": required,
        "required_validator_outcomes": required_outcomes,
        "latest_validator_outcomes": validator_outcomes,
        "evidence_freshness": {
            "ledger_valid": evidence_valid,
            "repository_snapshot_status": snapshot.get("git_snapshot_status", "unavailable"),
            "all_criteria_fresh_pass": all_criteria_pass,
            "all_required_validators_fresh_pass": required_pass,
        },
        "unresolved_failures": unresolved_failures,
        "policy_denials": policy_denials,
        "limitations": [
            "Anchors detect ledger rewrites only while the user-local anchor store remains outside the attacker-controlled write scope.",
            "Policy denials include only decisions persisted in this session evidence; host-side denials may not be recorded.",
            "The local checkout identity is a hash of its path and does not authenticate a remote repository identity.",
            "The diff identity hashes the Git index and unignored worktree snapshot; it does not contain source content or a patch.",
        ],
        "status": status,
        "basis_sha256": sha256(basis),
    }
    receipt["receipt_sha256"] = sha256(receipt)
    return validate_receipt(receipt)


def verify_receipt(receipt_path: Path, session_dir: Path, cwd: Path | None = None) -> tuple[bool, str, str | None]:
    """Verify self-integrity and recompute every claim from current evidence."""
    try:
        supplied = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False, "receipt_unreadable_or_invalid_json", None
    if not isinstance(supplied, dict) or supplied.get("receipt_version") != RECEIPT_VERSION:
        return False, "unsupported_receipt_format", None
    try:
        validate_receipt(supplied)
    except ValueError:
        return False, "receipt_schema_violation", None
    except RuntimeError:
        return False, "receipt_schema_unavailable", None
    supplied_digest = supplied.get("receipt_sha256")
    unsigned = dict(supplied)
    unsigned.pop("receipt_sha256", None)
    if not isinstance(supplied_digest, str) or sha256(unsigned) != supplied_digest:
        return False, "receipt_digest_mismatch", None
    current = build_receipt(session_dir, cwd)
    # Ignore only the creation time and digest; every exported claim must match.
    for candidate in (supplied, current):
        candidate.pop("receipt_sha256", None)
        candidate.pop("generated_at", None)
    if canonical_json(supplied) != canonical_json(current):
        return False, "receipt_does_not_match_current_evidence", current.get("status")
    return True, "receipt_matches_current_evidence", current.get("status")


def human_summary(receipt: dict) -> str:
    criteria = receipt.get("criteria", [])
    outcomes = receipt.get("required_validator_outcomes", [])
    lines = [
        f"Gravitas Proof: {receipt.get('status')}",
        f"Task: {receipt.get('task_id')}  Session: {receipt.get('session_id')}",
        f"Host: {receipt.get('host', {}).get('name', 'unknown')}  Gravitas: {receipt.get('gravitas_version')}",
        f"Criteria: {sum(item.get('status') == 'PASS' for item in criteria)}/{len(criteria)} fresh PASS",
        f"Required validators: {sum(item.get('verdict') == 'PASS' and item.get('fresh') for item in outcomes)}/{len(outcomes)} fresh PASS",
        f"Unresolved failures: {receipt.get('unresolved_failures', {}).get('count', 0)}",
        f"Receipt SHA-256: {receipt.get('receipt_sha256')}",
    ]
    return "\n".join(lines)


def main(args) -> int:
    cwd = Path.cwd()
    session_dir = Path(args.session_dir).resolve() if args.session_dir else _latest_session(cwd)
    if session_dir is None or not session_dir.is_dir():
        print(json.dumps({"error": "no Gravitas session found; pass --session-dir"}))
        return 1
    if args.verify is not None:
        receipt_path = Path(args.verify) if args.verify else cwd / ".gravitas" / "proof.json"
        valid, reason, status = verify_receipt(receipt_path, session_dir, cwd)
        print(json.dumps({"valid": valid, "reason": reason, "status": status}, indent=2))
        return 0 if valid else 1

    receipt = build_receipt(session_dir, cwd)
    if args.output:
        Path(args.output).write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(receipt, indent=2, ensure_ascii=False))
    else:
        print(human_summary(receipt))
    return 0
