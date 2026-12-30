#!/usr/bin/env python3
"""Bounded, diagnostic-only analysis of existing session ledgers.

The linter reports a small set of deterministic patterns. It never changes
session state or contributes evidence to the completion gate. Raw tool input,
paths, and failure text are intentionally omitted from output.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

from evidence_chain import anchor_path, resolution_matches, resolution_records, verify_with_anchor
from gravitas_evidence import native_validator_match, owned_validator_pass

DEFAULT_MAX_EVENTS = 5_000
DEFAULT_MAX_BYTES = 4_000_000
MAX_EVENTS = 50_000
MAX_BYTES = 16_000_000
MAX_LINE_BYTES = 64_000
MAX_STATE_BYTES = 64_000
DEFAULT_MAX_TOOL_CALLS = 50
REPEATED_FAILURE_LIMIT = 3
REPEATED_READ_MINIMUM = 4
REPEATED_READ_RATIO = 0.5
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_FAILURE_TEXT = re.compile(
    r"(?i)\b(?:traceback|assertionerror|verdict:\s*fail|syntaxerror|fatal error|non[- ]zero exit)\b"
    r"|(^|\s)(?:FAILED|ERROR:|FAIL:)"
)
_COMPLETE_PHASES = frozenset({"complete", "completed", "done", "verified"})
_HIGH_IMPACT_SEGMENTS = frozenset({"auth", "security", "schema", "migration", "permission"})

REMEDIATIONS = {
    "repeated_failed_action": (
        "Stop repeating this identical failed action. Re-read its target and the latest failure, "
        "change the diagnosis or strategy, and retry only when new evidence supports it."
    ),
    "unchanged_repeated_reads": (
        "Repeated successful reads returned unchanged content without an intervening write. "
        "Stop rereading those files; use new evidence or run a focused validator."
    ),
    "stale_validator_pass": (
        "A write followed the latest validator PASS for a criterion. Re-run every assigned "
        "validator after the final edit before claiming completion."
    ),
}


def _read_jsonl(path: Path, max_events: int, max_bytes: int) -> tuple[list[dict], dict]:
    """Read a bounded JSONL prefix and report any skipped or unavailable input."""
    stats = {
        "exists": path.is_file(),
        "records": 0,
        "malformed_lines": 0,
        "bytes_read": 0,
        "truncated": False,
        "unreadable": False,
    }
    records: list[dict] = []
    if not stats["exists"]:
        return records, stats

    try:
        stats["size_bytes"] = path.stat().st_size
        if stats["size_bytes"] > max_bytes:
            stats["truncated"] = True
        with path.open("rb") as handle:
            lines = 0
            while lines < max_events:
                remaining = max_bytes - stats["bytes_read"]
                if remaining <= 0:
                    stats["truncated"] = True
                    break
                bound = min(MAX_LINE_BYTES, remaining)
                raw = handle.readline(bound)
                if not raw:
                    break
                stats["bytes_read"] += len(raw)
                lines += 1
                if (len(raw) == bound and not raw.endswith(b"\n")
                        and handle.tell() < stats["size_bytes"]):
                    stats["truncated"] = True
                    break
                if not raw.strip():
                    continue
                try:
                    value = json.loads(raw.decode("utf-8"))
                except (UnicodeError, json.JSONDecodeError):
                    stats["malformed_lines"] += 1
                    continue
                if not isinstance(value, dict):
                    stats["malformed_lines"] += 1
                    continue
                records.append(value)
            if lines >= max_events and handle.tell() < stats["size_bytes"]:
                stats["truncated"] = True
    except OSError:
        stats["unreadable"] = True
    stats["records"] = len(records)
    return records, stats


def _bounded_inputs(session_dir: Path, max_events: int, max_bytes: int):
    evidence, evidence_stats = _read_jsonl(session_dir / "evidence.jsonl", max_events, max_bytes)
    failures, failure_stats = _read_jsonl(session_dir / "failures.jsonl", max_events, max_bytes)
    return evidence, failures, evidence_stats, failure_stats


def _evidence_integrity(session_dir: Path, evidence: list[dict], stats: dict, max_bytes: int) -> tuple[bool, str]:
    if stats["unreadable"] or stats["truncated"] or stats["malformed_lines"]:
        return False, "input_incomplete"
    if not any(isinstance(row.get("event_hash"), str) for row in evidence):
        return False, "no_anchored_records"
    try:
        anchor = anchor_path(session_dir)
        if anchor.exists() and anchor.stat().st_size > max_bytes:
            return False, "anchor_limit_exceeded"
        valid, _ = verify_with_anchor(session_dir)
    except OSError:
        return False, "anchor_unavailable"
    return (True, "verified") if valid else (False, "unverified_or_invalid")


def _failure_repetitions(failures: list[dict], resolutions: dict[str, dict]) -> tuple[int, int, int, int]:
    active_counts: dict[str, int] = defaultdict(int)
    invalid_resolutions = 0
    for row in failures:
        fingerprint = row.get("fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint or len(fingerprint) > 128:
            continue
        if row.get("resolved") is True:
            record = resolutions.get(row.get("resolution_id"))
            if resolution_matches(row, record):
                active_counts[fingerprint] = 0
            else:
                invalid_resolutions += 1
            continue
        active_counts[fingerprint] += 1
    repeated = [count for count in active_counts.values() if count >= REPEATED_FAILURE_LIMIT]
    return len(repeated), max(repeated, default=0), invalid_resolutions, sum(active_counts.values())


def _read_repetitions(evidence: list[dict]) -> tuple[int, int]:
    last_hash_by_file: dict[str, str] = {}
    total_reads = duplicates = 0
    for row in evidence:
        source = row.get("source")
        if source == "write":
            target = row.get("file")
            if isinstance(target, str) and target:
                last_hash_by_file.pop(target, None)
            else:
                last_hash_by_file.clear()
        elif source == "read":
            target, content_hash = row.get("file"), row.get("file_sha256")
            if (not isinstance(target, str) or not target or not isinstance(content_hash, str)
                    or not _SHA256.fullmatch(content_hash)):
                continue
            total_reads += 1
            if last_hash_by_file.get(target) == content_hash:
                duplicates += 1
            last_hash_by_file[target] = content_hash
    return total_reads, duplicates


def _last_workspace_write(evidence: list[dict]) -> int:
    """Ignore only paired native validator wrappers around a successful run."""
    # Group once so matching each operation never rescans the whole trace.
    operations = defaultdict(list)
    last_write = -1
    for index, row in enumerate(evidence):
        if row.get("source") == "write":
            identifier = row.get("mutation_id") if row.get("mutation_kind") == "native_validator" else None
            if not isinstance(identifier, str) or not _SHA256.fullmatch(identifier):
                last_write = index
                continue
            operations[identifier].append(index)
        elif row.get("source") == "validator":
            identifier = row.get("native_operation_id")
            if isinstance(identifier, str) and _SHA256.fullmatch(identifier):
                operations[identifier].append(index)

    previous_snapshot = None
    for indices in operations.values():
        rows = [evidence[i] for i in indices]
        if len(rows) == 3 and native_validator_match(rows[1], rows):
            snapshot = tuple(rows[1].get(k) for k in ("working_tree_sha256", "git_head", "contract_sha256"))
            if previous_snapshot is not None and snapshot != previous_snapshot:
                last_write = max(last_write, indices[0])
            previous_snapshot = snapshot
            continue
        # Minimal diagnostic traces can omit command and run bindings. Only
        # recognize an unambiguous adjacent intent / PASS / completion triple.
        if len(rows) == 2 and indices[1] == indices[0] + 2:
            intent, completion = rows
            run = evidence[indices[0] + 1]
            if (intent.get("source") == completion.get("source") == "write"
                    and intent.get("mutation_phase") == "intent" and completion.get("mutation_phase") == "completion"
                    and completion.get("success", True) is True
                    and "native_command_sha256" not in intent and "native_command_sha256" not in completion
                    and "native_operation_id" not in run and run.get("source") == "validator"
                    and run.get("verdict") == "PASS"):
                continue
        for index in indices:
            if evidence[index].get("source") == "write":
                last_write = max(last_write, index)
    return last_write


def _stale_validator_passes(evidence: list[dict]) -> int:
    latest_by_validator_criterion: dict[tuple[str, str], tuple[int, str]] = {}
    last_mutation = _last_workspace_write(evidence)
    for index, row in enumerate(evidence):
        if row.get("source") != "validator":
            continue
        validator_id, criteria = row.get("validator_id"), row.get("criterion_ids")
        if not isinstance(validator_id, str) or not isinstance(criteria, list):
            continue
        verdict = row.get("verdict")
        for criterion in criteria:
            if isinstance(criterion, str) and criterion:
                latest_by_validator_criterion[(validator_id, criterion)] = (index, verdict)
    return sum(
        1 for index, verdict in latest_by_validator_criterion.values()
        if verdict == "PASS" and index < last_mutation
    )


def _state_metadata(session_dir: Path) -> tuple[dict, dict]:
    """Read only the small state fields needed by deterministic diagnostics."""
    path = session_dir / "state.json"
    stats = {"exists": path.is_file(), "unreadable": False, "malformed": False,
             "oversized": False, "bytes_read": 0}
    if not stats["exists"]:
        return {}, stats
    try:
        size = path.stat().st_size
        if size > MAX_STATE_BYTES:
            stats["oversized"] = True
            return {}, stats
        raw = path.read_bytes()
        stats["bytes_read"] = len(raw)
        value = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        stats["unreadable"] = True
        return {}, stats
    if not isinstance(value, dict):
        stats["malformed"] = True
        return {}, stats
    return value, stats


def _fresh_owned_pass(evidence: list[dict]) -> bool:
    """Return whether an owned PASS follows every recorded workspace write."""
    last_write = _last_workspace_write(evidence)
    return any(i > last_write and owned_validator_pass(row)
               for i, row in enumerate(evidence))


def _completion_claim(state: dict) -> bool:
    phase = state.get("phase")
    return ((isinstance(phase, str) and phase.strip().lower() in _COMPLETE_PHASES)
            or state.get("claimed_success") is True)


def _additional_findings(evidence: list[dict], failures: list[dict], state: dict,
                         max_tool_calls: int, truncated: bool,
                         evidence_anchored: bool,
                         unresolved_failure_count: int) -> list[dict]:
    """Detect bounded ledger-visible loop, completion, and verification gaps."""
    findings: list[dict] = []
    active_failures = [row for row in failures if row.get("resolved") is not True]
    action_count = len(evidence) + len(active_failures)
    if action_count > max_tool_calls:
        findings.append({
            "pattern": "excessive_tool_calls", "severity": "medium",
            "count": action_count,
            "evidence": {"observed_actions": action_count, "threshold": max_tool_calls,
                         "observed_prefix_truncated": truncated},
            "confidence": "diagnostic_only",
            "remediation": (
                f"Session logged {action_count} actions (budget {max_tool_calls}) without converging — "
                "narrow scope, compact progress with `gravitas summarize`, or split remaining work into a focused child contract."
            ),
        })

    writes = [row for row in evidence if row.get("source") == "write"]
    fresh_pass = evidence_anchored and _fresh_owned_pass(evidence)
    has_owned_pass = evidence_anchored and any(owned_validator_pass(row) for row in evidence)
    active_failure_count = unresolved_failure_count
    raw_replans = state.get("replan_count", 0)
    replan_count = raw_replans if type(raw_replans) is int and raw_replans >= 0 else 0
    phase = state.get("phase") if isinstance(state.get("phase"), str) else ""
    phase_replanning = phase.strip().lower() == "replan"
    if (not fresh_pass and ((replan_count >= 2) or
                            (phase_replanning and active_failure_count >= 2) or
                            (active_failure_count >= 3 and len(writes) >= 2))):
        findings.append({
            "pattern": "unproductive_replanning", "severity": "high",
            "count": max(replan_count, active_failure_count),
            "evidence": {"replan_count": replan_count,
                         "phase_replanning": phase_replanning,
                         "failures": active_failure_count, "writes": len(writes),
                         "fresh_owned_validator_pass": fresh_pass},
            "confidence": "diagnostic_only",
            "remediation": (
                f"Unproductive replanning loop ({active_failure_count} failures, {len(writes)} writes, "
                f"{1 if has_owned_pass else 0} owned validator PASSes) — isolate a minimal failing reproducer via "
                "`gravitas repro` before editing again."
            ),
        })

    completion_claim = _completion_claim(state)
    if completion_claim and not fresh_pass:
        findings.append({
            "pattern": "premature_completion", "severity": "critical", "count": 1,
            "evidence": {"completion_claim": True, "fresh_owned_validator_pass": False},
            "confidence": "diagnostic_only",
            "remediation": (
                "Premature completion claim: self-review or stale runs never clear the gate. "
                "Run declared validators with `gravitas validator` and verify with `gravitas verify`."
            ),
        })

    written_paths = set()
    high_impact = False
    for row in writes:
        raw = row.get("file")
        if not isinstance(raw, str) or not raw:
            continue
        normalized = raw.replace("\\", "/").lower()
        written_paths.add(normalized)
        parts = [part for part in normalized.split("/") if part]
        if (".github" in parts or any(part in _HIGH_IMPACT_SEGMENTS for part in parts)
                or any(part.endswith(".schema.json") for part in parts)
                or "contract.json" in parts):
            high_impact = True
    if (writes and not fresh_pass
            and (high_impact or len(written_paths) >= 3)):
        findings.append({
            "pattern": "high_impact_unverified_edits", "severity": "high",
            "count": len(written_paths),
            "evidence": {"unverified_file_count": len(written_paths),
                         "high_impact_edits": high_impact},
            "confidence": "diagnostic_only",
            "remediation": (
                f"High-impact unverified edits across {len(written_paths)} file(s) with no post-edit check — "
                "run targeted validation (`gravitas validators --changed ...`) before continuing."
            ),
        })

    contradictions = []
    for row in evidence:
        if row.get("verdict") != "PASS":
            continue
        reasons = []
        if row.get("success") is False:
            reasons.append("success=false")
        exit_code = row.get("exit_code")
        if type(exit_code) is int and exit_code != 0:
            reasons.append("nonzero_exit_code")
        if row.get("timed_out") is True:
            reasons.append("timed_out")
        if row.get("leftover_processes") is True:
            reasons.append("leftover_processes")
        snippet = "\n".join(str(row.get(key, "")) for key in ("output_snippet", "evidence"))
        if _FAILURE_TEXT.search(snippet):
            reasons.append("failure_text_in_output")
        if reasons:
            contradictions.append(reasons)
    latest_validator = next((row for row in reversed(evidence)
                             if row.get("source") == "validator"), None)
    if completion_claim and latest_validator and latest_validator.get("verdict") == "FAIL":
        contradictions.append(["completion_claim_with_failing_validator"])
    if contradictions:
        reasons = ", ".join(contradictions[0])
        findings.append({
            "pattern": "completion_vs_tool_output_contradiction", "severity": "critical",
            "count": len(contradictions),
            "evidence": {"contradiction_count": len(contradictions), "first_reasons": contradictions[0]},
            "confidence": "diagnostic_only",
            "remediation": (
                f"Completion-vs-tool-output contradiction ({reasons}) — treat the verdict as FAIL, inspect the failing run, "
                "and do not report completion until the validator exits 0 cleanly."
            ),
        })
    return findings


def lint_trace(session_dir: Path, *, max_events: int = DEFAULT_MAX_EVENTS,
               max_bytes: int = DEFAULT_MAX_BYTES,
               max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS) -> dict:
    """Return bounded JSON-safe findings from one session's existing ledgers."""
    if type(max_events) is not int or not 1 <= max_events <= MAX_EVENTS:
        raise ValueError("max_events is outside the supported range")
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_BYTES:
        raise ValueError("max_bytes is outside the supported range")
    if type(max_tool_calls) is not int or not 1 <= max_tool_calls <= MAX_EVENTS:
        raise ValueError("max_tool_calls is outside the supported range")
    session_dir = Path(session_dir)
    if not session_dir.is_dir():
        return {"status": "unavailable", "reason": "session_directory_unavailable", "diagnostic_only": True}

    evidence, failures, evidence_stats, failure_stats = _bounded_inputs(session_dir, max_events, max_bytes)
    state, state_stats = _state_metadata(session_dir)
    evidence_anchored, integrity_code = _evidence_integrity(
        session_dir, evidence, evidence_stats, max_bytes)
    resolutions = resolution_records(evidence) if evidence_anchored else {}
    repeated_failures, max_attempts, invalid_resolutions, unresolved_failures = _failure_repetitions(
        failures, resolutions)
    total_reads, duplicate_reads = _read_repetitions(evidence)
    stale_passes = _stale_validator_passes(evidence)

    findings = []
    if repeated_failures:
        findings.append({
            "pattern": "repeated_failed_action",
            "repeated_fingerprints": repeated_failures,
            "max_attempts": max_attempts,
            "threshold": REPEATED_FAILURE_LIMIT,
            "confidence": "diagnostic_only",
            "remediation": REMEDIATIONS["repeated_failed_action"],
        })
    ratio = duplicate_reads / total_reads if total_reads else 0.0
    if total_reads >= REPEATED_READ_MINIMUM and ratio >= REPEATED_READ_RATIO:
        findings.append({
            "pattern": "unchanged_repeated_reads",
            "duplicate_reads": duplicate_reads,
            "successful_hashed_reads": total_reads,
            "duplicate_ratio": round(ratio, 2),
            "confidence": "diagnostic_only",
            "remediation": REMEDIATIONS["unchanged_repeated_reads"],
        })
    if stale_passes:
        findings.append({
            "pattern": "stale_validator_pass",
            "stale_validator_results": stale_passes,
            "confidence": "diagnostic_only",
            "remediation": REMEDIATIONS["stale_validator_pass"],
        })

    findings.extend(_additional_findings(
        evidence, failures, state, max_tool_calls,
        evidence_stats["truncated"] or failure_stats["truncated"],
        evidence_anchored, unresolved_failures,
    ))

    input_complete = all(
        stats["exists"] and not stats["unreadable"] and not stats["truncated"]
        and not stats["malformed_lines"]
        for stats in (evidence_stats, failure_stats)
    ) and state_stats["exists"] and not (
        state_stats["unreadable"] or state_stats["malformed"] or state_stats["oversized"]
    )
    limitations = [
        "Failure records are not hash-linked; repeat-failure findings are diagnostic only.",
        "Existing session ledgers do not capture every tool call, reasoning step, or completion claim; this linter does not infer those patterns.",
        "Findings never update evidence, acceptance criteria, or the completion gate.",
    ]
    if not evidence_anchored:
        limitations.append("Evidence-based findings are unverified because the evidence chain is not fully anchored.")
    if invalid_resolutions:
        limitations.append("Unanchored failure-resolution markers were ignored.")
    if not input_complete:
        limitations.append("One or both ledgers were missing, malformed, unreadable, or truncated by the configured limits.")
    if (not state_stats["exists"] or state_stats["unreadable"]
            or state_stats["malformed"] or state_stats["oversized"]):
        limitations.append("State metadata was unavailable or invalid; replanning and completion-claim findings may be incomplete.")

    return {
        "status": "complete" if input_complete else "partial",
        "diagnostic_only": True,
        "evidence_chain": {"anchored": evidence_anchored, "status": integrity_code},
        "inputs": {
            "evidence": evidence_stats,
            "failures": failure_stats,
            "state": state_stats,
            "limits_per_file": {"max_events": max_events, "max_bytes": max_bytes},
        },
        "findings": findings,
        "limitations": limitations,
    }
