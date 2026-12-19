#!/usr/bin/env python3
"""Emit the minimum durable context needed to resume a Gravitas session."""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path


def find_session_dir() -> Path | None:
    sessions = Path(".gravitas/sessions")
    if not sessions.exists():
        return None
    available = [path for path in sessions.iterdir() if path.is_dir()]
    return max(available, key=lambda path: path.stat().st_mtime) if available else None


def load_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain an object")
    return value


def resume_context(session_dir: Path) -> dict:
    """Minimum durable context plus the full handoff summary.

    Top-level phase/next_action keys are kept for backward compatibility;
    the nested ``summary`` carries the complete durable state.
    """
    from gravitas_context import summarize_session
    contract = load_json(session_dir / "contract.json")
    if not contract:
        raise ValueError("session contract is empty")
    warnings = []
    try:
        state = load_json(session_dir / "state.json")
    except (OSError, ValueError):
        state = {}
        warnings.append("Session state is unavailable; reconstructed available fields from evidence.")
    summary = summarize_session(session_dir)
    criteria = summary["acceptance_criteria"]
    context = {
        "task_id": state.get("task_id", session_dir.name),
        "objective": contract.get("objective"),
        "mode": contract.get("mode"),
        "phase": state.get("phase"),
        "completed_criteria": [key for key, value in criteria.items() if value["status"] == "PASS"],
        "pending_criteria": [key for key, value in criteria.items() if value["status"] != "PASS"],
        "files_touched": summary["files_modified"],
        "read_files": summary["files_inspected"],
        "verification_targets": state.get("verification_targets", []),
        "known_failures": [failure["cause"] for failure in summary["failed_approaches"]],
        "next_action": state.get("next_action"),
    }
    if warnings:
        context["recovery_warnings"] = warnings
        context["next_action"] = "Review recovered evidence and rerun pending validators."
        summary["next_action"] = context["next_action"]
    context["summary"] = summary
    return context


def main():
    parser = argparse.ArgumentParser(description="Show compact context for a resumed Gravitas session")
    parser.add_argument("--session-dir")
    args = parser.parse_args()
    session_dir = Path(args.session_dir) if args.session_dir else find_session_dir()
    if not session_dir:
        print("No Gravitas session found.", file=sys.stderr)
        return 1
    try:
        context = resume_context(session_dir)
    except (OSError, ValueError) as error:
        print(json.dumps({"error": f"Cannot resume session: {error}"}), file=sys.stderr)
        return 1
    print(json.dumps(context, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
