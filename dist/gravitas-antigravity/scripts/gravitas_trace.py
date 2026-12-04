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

DEFAULT_MAX_EVENTS = 5_000
DEFAULT_MAX_BYTES = 4_000_000
MAX_EVENTS = 50_000
MAX_BYTES = 16_000_000
MAX_LINE_BYTES = 64_000
REPEATED_FAILURE_LIMIT = 3
REPEATED_READ_MINIMUM = 4
REPEATED_READ_RATIO = 0.5
UNPRODUCTIVE_FAILURE_LIMIT = 3
UNPRODUCTIVE_WRITE_LIMIT = 2
HIGH_IMPACT_EDIT_FILES = 3
EXCESSIVE_ACTIONS_LIMIT = 200
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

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
    "unproductive_replanning": (
        "Repeated unresolved failures and edits occurred with zero passing validators. "
        "Isolate a minimal failing reproducer before making further edits."
    ),
    "high_impact_unverified_edits": (
        "Multiple distinct files were modified without a subsequent validator PASS. "
        "Run targeted validators before continuing or claiming completion."
    ),
    "completion_contradiction": (
        "One or more PASS verdicts co-occurred with failing exit codes, timeouts, or leftover processes. "
        "Inspect and re-run the affected checks cleanly."
    ),
    "excessive_ledger_actions": (
        "Session logged a high volume of ledger actions without converging. "
        "Narrow scope, summarize state, or split remaining work into a focused contract."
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
    unresolved_total = sum(active_counts.values())
    return len(repeated), max(repeated, default=0), invalid_resolutions, unresolved_total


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


def _is_non_completion_write(row: dict) -> bool:
    return row.get("source") == "write" and not (
        row.get("mutation_kind") == "native_validator"
        and row.get("mutation_phase") == "completion"
    )


def _stale_validator_passes(evidence: list[dict]) -> int:
    latest_by_validator_criterion: dict[tuple[str, str], tuple[int, str]] = {}
    last_mutation = -1
    for index, row in enumerate(evidence):
        if _is_non_completion_write(row):
            last_mutation = index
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


def _unverified_edits(evidence: list[dict]) -> tuple[int, int]:
    """Count distinct files and writes occurring after the latest validator PASS."""
    last_pass = -1
    for index, row in enumerate(evidence):
        if row.get("source") == "validator" and row.get("verdict") == "PASS":
            last_pass = index
    distinct_files: set[str] = set()
    unverified_writes = 0
    for row in evidence[last_pass + 1:]:
        if not _is_non_completion_write(row):
            continue
        unverified_writes += 1
        target = row.get("file")
        if isinstance(target, str) and target:
            distinct_files.add(target)
    return len(distinct_files), unverified_writes


def _completion_contradictions(evidence: list[dict]) -> int:
    """Count PASS verdicts paired with failing exit codes, timeouts, or leftover processes."""
    contradictions = 0
    for row in evidence:
        if row.get("verdict") != "PASS":
            continue
        exit_code = row.get("exit_code")
        bad_exit = isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0
        if (row.get("success") is False or bad_exit
                or row.get("timed_out") is True or row.get("leftover_processes") is True):
            contradictions += 1
    return contradictions


def lint_trace(session_dir: Path, *, max_events: int = DEFAULT_MAX_EVENTS,
               max_bytes: int = DEFAULT_MAX_BYTES) -> dict:
    """Return bounded JSON-safe findings from one session's existing ledgers."""
    if type(max_events) is not int or not 1 <= max_events <= MAX_EVENTS:
        raise ValueError("max_events is outside the supported range")
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_BYTES:
        raise ValueError("max_bytes is outside the supported range")
    session_dir = Path(session_dir)
    if not session_dir.is_dir():
        return {"status": "unavailable", "reason": "session_directory_unavailable", "diagnostic_only": True}

    evidence, failures, evidence_stats, failure_stats = _bounded_inputs(session_dir, max_events, max_bytes)
    evidence_anchored, integrity_code = _evidence_integrity(
        session_dir, evidence, evidence_stats, max_bytes)
    resolutions = resolution_records(evidence) if evidence_anchored else {}
    repeated_failures, max_attempts, invalid_resolutions, unresolved_failures = _failure_repetitions(
        failures, resolutions)
    total_reads, duplicate_reads = _read_repetitions(evidence)
    stale_passes = _stale_validator_passes(evidence)
    write_events = sum(1 for row in evidence if _is_non_completion_write(row))
    passing_validators = sum(
        1 for row in evidence if row.get("source") == "validator" and row.get("verdict") == "PASS"
    )
    unverified_files, unverified_writes = _unverified_edits(evidence)
    contradictions = _completion_contradictions(evidence)
    total_actions = len(evidence) + len(failures)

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
    if (unresolved_failures >= UNPRODUCTIVE_FAILURE_LIMIT
            and write_events >= UNPRODUCTIVE_WRITE_LIMIT and passing_validators == 0):
        findings.append({
            "pattern": "unproductive_replanning",
            "unresolved_failures": unresolved_failures,
            "writes": write_events,
            "passing_validators": passing_validators,
            "confidence": "diagnostic_only",
            "remediation": REMEDIATIONS["unproductive_replanning"],
        })
    if unverified_files >= HIGH_IMPACT_EDIT_FILES:
        findings.append({
            "pattern": "high_impact_unverified_edits",
            "distinct_files": unverified_files,
            "unverified_writes": unverified_writes,
            "threshold": HIGH_IMPACT_EDIT_FILES,
            "confidence": "diagnostic_only",
            "remediation": REMEDIATIONS["high_impact_unverified_edits"],
        })
    if contradictions:
        findings.append({
            "pattern": "completion_contradiction",
            "contradictory_passes": contradictions,
            "confidence": "diagnostic_only",
            "remediation": REMEDIATIONS["completion_contradiction"],
        })
    if total_actions > EXCESSIVE_ACTIONS_LIMIT:
        findings.append({
            "pattern": "excessive_ledger_actions",
            "total_actions": total_actions,
            "evidence_events": len(evidence),
            "failure_events": len(failures),
            "threshold": EXCESSIVE_ACTIONS_LIMIT,
            "confidence": "diagnostic_only",
            "remediation": REMEDIATIONS["excessive_ledger_actions"],
        })

    input_complete = all(
        stats["exists"] and not stats["unreadable"] and not stats["truncated"]
        and not stats["malformed_lines"]
        for stats in (evidence_stats, failure_stats)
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

    return {
        "status": "complete" if input_complete else "partial",
        "diagnostic_only": True,
        "evidence_chain": {"anchored": evidence_anchored, "status": integrity_code},
        "inputs": {
            "evidence": evidence_stats,
            "failures": failure_stats,
            "limits_per_file": {"max_events": max_events, "max_bytes": max_bytes},
        },
        "findings": findings,
        "limitations": limitations,
    }
