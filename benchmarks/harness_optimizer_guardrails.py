"""Offline preflight checks for harness-optimizer research proposals.

This module does not execute proposals, read task repositories, or apply patches.
It only rejects candidate metadata before a separate evaluator is run.
"""
from __future__ import annotations

from pathlib import PurePosixPath
import re


# Policy, validation, host hooks, and this preflight stay outside the optimizer's
# action space. Maintainers can revise this list through ordinary review.
IMMUTABLE_PATHS = (
    ".github/workflows/",
    "adapters/opencode/permissions/",
    "adapters/opencode/plugin/gravitas.js",
    "benchmarks/harness_optimizer_guardrails.py",
    "docs/research/harness-optimizer-experiment.schema.json",
    "plugins/gravitas-antigravity/hooks.json",
    "plugins/gravitas-antigravity/scripts/evidence_chain.py",
    "plugins/gravitas-antigravity/scripts/gravitas_action.py",
    "plugins/gravitas-antigravity/scripts/gravitas_evidence.py",
    "plugins/gravitas-antigravity/scripts/gravitas_policy.py",
    "plugins/gravitas-antigravity/scripts/gravitas_verify.py",
    "plugins/gravitas-antigravity/scripts/post_invocation.py",
    "plugins/gravitas-antigravity/scripts/post_tool.py",
    "plugins/gravitas-antigravity/scripts/pre_tool.py",
    "plugins/gravitas-antigravity/scripts/repro_runner.py",
    "plugins/gravitas-antigravity/scripts/stop_gate.py",
    "plugins/gravitas-antigravity/scripts/validator_runner.py",
    "schemas/contract.json",
    "schemas/evidence.schema.json",
)


def _repo_path(value: str) -> str:
    if (not isinstance(value, str) or not value or "\\" in value
            or value.startswith("/") or re.match(r"^[A-Za-z]:", value)):
        raise ValueError("changed paths must be normalized repository-relative POSIX paths")
    path = PurePosixPath(value)
    if path.as_posix() != value or any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError("changed paths must be normalized repository-relative POSIX paths")
    return value


def _task_set(values: list[str], label: str) -> set[str]:
    if (not isinstance(values, (list, tuple))
            or any(not isinstance(task_id, str) or not task_id.strip() for task_id in values)):
        raise ValueError(f"{label} task IDs must be non-empty strings")
    if len(values) != len(set(values)):
        raise ValueError(f"{label} task IDs must be unique")
    return set(values)


def validate_candidate(
    *,
    changed_paths: list[str],
    selected_task_ids: list[str],
    development_task_ids: list[str],
    holdout_task_ids: list[str],
    candidate_count: int = 1,
) -> None:
    """Reject multiple candidates, holdout use, or edits to protected paths."""
    if not isinstance(candidate_count, int) or isinstance(candidate_count, bool) or candidate_count != 1:
        raise ValueError("one candidate is allowed per experiment")
    if not isinstance(changed_paths, (list, tuple)) or not changed_paths:
        raise ValueError("a candidate must name at least one changed path")

    paths = [_repo_path(path) for path in changed_paths]
    if len(paths) != len(set(paths)):
        raise ValueError("changed paths must be unique")
    for path in paths:
        if any(path == protected.rstrip("/")
               or (protected.endswith("/") and path.startswith(protected))
               for protected in IMMUTABLE_PATHS):
            raise ValueError(f"candidate changes an immutable control path: {path}")

    selected = _task_set(selected_task_ids, "selected")
    development = _task_set(development_task_ids, "development")
    holdout = _task_set(holdout_task_ids, "holdout")
    if development & holdout:
        raise ValueError("development and holdout task lists must be disjoint")
    if selected & holdout:
        raise ValueError("holdout tasks cannot be selected for development evaluation")
    if not selected or not selected <= development:
        raise ValueError("selected tasks must be a non-empty subset of development tasks")


def promotion_disposition(
    *,
    prediction_met: bool,
    no_regressions: bool,
    overhead_within_budget: bool,
) -> str:
    """A candidate can be rejected or sent for review, never auto-promoted."""
    if any(not isinstance(result, bool)
           for result in (prediction_met, no_regressions, overhead_within_budget)):
        raise ValueError("evaluation gates must be booleans")
    if not (prediction_met and no_regressions and overhead_within_budget):
        return "rejected"
    return "review_required"
