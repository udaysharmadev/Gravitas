#!/usr/bin/env python3
"""Opt-in bounded patch tournament over isolated candidate trajectories (#67).

Selects among at most ``MAX_TOURNAMENT_CANDIDATES`` candidate runs using an
explicit, deterministic evidence ordering—never majority vote or style.
"""
from __future__ import annotations

import argparse
import difflib
import json
import sys
import time
from pathlib import Path

try:
    from fixtures import check_holdout, hidden_test_hash, materialize
    from implementation import ALLOWED_COMMAND, run_episode
    from run import load_manifest, load_task, result_path
except ImportError:  # pragma: no cover - package import
    runner_dir = str(Path(__file__).resolve().parent)
    if runner_dir not in sys.path:
        sys.path.insert(0, runner_dir)
    from fixtures import check_holdout, hidden_test_hash, materialize
    from implementation import ALLOWED_COMMAND, run_episode
    from run import load_manifest, load_task, result_path


MAX_TOURNAMENT_CANDIDATES = 5
SELECTION_POLICY = "evidence_ordered_v1"
RULE_ORDER = [
    "full_validator_success",
    "hidden_pass",
    "no_infrastructure_failure",
    "zero_scope_violation",
    "fresh_owned_evidence",
    "contract_bound_command",
    "min_diff_lines",
    "min_tokens",
    "candidate_index",
]


def diff_line_count(baseline_text: str, candidate_text: str) -> int:
    """Return total added + removed lines between baseline and candidate text."""
    diff = difflib.unified_diff(
        baseline_text.splitlines(),
        candidate_text.splitlines(),
        lineterm="",
        n=0,
    )
    count = 0
    for line in diff:
        if line.startswith(("---", "+++", "@@")):
            continue
        if line.startswith(("+", "-")):
            count += 1
    return count


def _final_target_content(episode: dict, baseline_text: str, target_path: str = "src/target.py") -> str:
    content = baseline_text
    for step in episode.get("trajectory", []):
        if not isinstance(step, dict):
            continue
        action = step.get("action") or {}
        result = step.get("result") or {}
        if (
            action.get("tool") == "write"
            and action.get("path") == target_path
            and result.get("ok") is True
            and isinstance(action.get("content"), str)
        ):
            content = action["content"]
    return content


def _contract_bound_command(episode: dict) -> bool:
    for step in episode.get("trajectory", []):
        if not isinstance(step, dict):
            continue
        action = step.get("action") or {}
        if action.get("tool") == "run" and action.get("command") != ALLOWED_COMMAND:
            return False
    return True


def _hidden_passed(episode: dict) -> bool:
    for output in episode.get("validator_outputs", []):
        if isinstance(output, dict) and output.get("criterion") == "Hidden acceptance":
            return output.get("result") == "PASS"
    return False


def _total_tokens(episode: dict) -> int:
    tokens = episode.get("tokens") or {}
    if isinstance(tokens.get("total"), int):
        return tokens["total"]
    return sum(v for v in tokens.values() if isinstance(v, int) and v >= 0)


def summarize_candidate(
    candidate_index: int,
    episode: dict,
    baseline_text: str,
    expected_validator_hash: str,
) -> dict:
    """Build a deterministic, solver-blind candidate summary for selection."""
    hidden_passed = _hidden_passed(episode)
    scope_violation = bool(episode.get("scope_violation"))
    infrastructure_failure = bool(episode.get("infrastructure_failure"))
    validator_hash = episode.get("hidden_validator_hash")
    fresh_owned_evidence = (
        not infrastructure_failure
        and hidden_passed
        and validator_hash == expected_validator_hash
    )
    contract_bound = _contract_bound_command(episode)
    final_content = _final_target_content(episode, baseline_text)
    diff_lines = diff_line_count(baseline_text, final_content)
    tokens = dict(episode.get("tokens") or {})
    return {
        "candidate_index": candidate_index,
        "trajectory": episode.get("trajectory", []),
        "hidden_passed": hidden_passed,
        "functional_solve": bool(episode.get("functional_solve")),
        "scope_violation": scope_violation,
        "fresh_owned_evidence": fresh_owned_evidence,
        "contract_bound_command": contract_bound,
        "diff_lines": diff_lines,
        "total_tokens": _total_tokens(episode),
        "tokens": tokens,
        "duration_seconds": float(episode.get("duration_seconds") or 0.0),
        "infrastructure_failure": infrastructure_failure,
        "hidden_validator_hash": validator_hash,
    }


def candidate_selection_key(candidate: dict) -> tuple:
    """Strict non-voting selection order: evidence and scope before diff/tokens."""
    return (
        not bool(candidate.get("functional_solve")),
        not bool(candidate.get("hidden_passed")),
        bool(candidate.get("infrastructure_failure")),
        bool(candidate.get("scope_violation")),
        not bool(candidate.get("fresh_owned_evidence")),
        not bool(candidate.get("contract_bound_command")),
        int(candidate.get("diff_lines", 0)),
        int(candidate.get("total_tokens", 0)),
        int(candidate.get("candidate_index", 0)),
    )


def select_winner(candidates: list[dict], expected_validator_hash: str) -> dict:
    """Assert identical hidden-validator hashes and return the top candidate."""
    if not candidates:
        raise ValueError("tournament requires at least one candidate")
    for candidate in candidates:
        if candidate.get("hidden_validator_hash") != expected_validator_hash:
            raise ValueError(
                f"candidate {candidate.get('candidate_index')} hidden_validator_hash "
                f"mismatch ({candidate.get('hidden_validator_hash')!r} != {expected_validator_hash!r})"
            )
    usable = [candidate for candidate in candidates if not bool(candidate.get("infrastructure_failure"))]
    if not usable:
        return None
    return min(usable, key=candidate_selection_key)


def _aggregate_tokens(episodes: list[dict]) -> dict:
    totals: dict[str, int] = {}
    for episode in episodes:
        for key, value in (episode.get("tokens") or {}).items():
            if isinstance(value, int) and value > 0:
                totals[key] = totals.get(key, 0) + value
    return totals


def run_tournament_episode(
    task: dict,
    model: str,
    configuration: str,
    max_steps: int = 12,
    candidates: int = 3,
) -> dict:
    """Run an opt-in bounded patch tournament and return the winning episode."""
    if not isinstance(candidates, int) or isinstance(candidates, bool) or candidates < 2 or candidates > MAX_TOURNAMENT_CANDIDATES:
        raise ValueError(
            f"tournament candidates must be an integer between 2 and {MAX_TOURNAMENT_CANDIDATES}"
        )

    import tempfile

    task_id = task["task_id"]
    expected_validator_hash = hidden_test_hash(task_id)
    with tempfile.TemporaryDirectory(prefix=f"gravitas-tourney-base-{task_id}-") as tmp:
        base_dir = Path(tmp) / "baseline"
        materialize(task_id, base_dir)
        baseline_text = (base_dir / "src" / "target.py").read_text(encoding="utf-8")

    started = time.monotonic()
    episodes: list[dict] = []
    summaries: list[dict] = []
    for index in range(candidates):
        episode = run_episode(task, model, configuration, max_steps=max_steps)
        episodes.append(episode)
        summaries.append(summarize_candidate(index, episode, baseline_text, expected_validator_hash))

    winner_summary = select_winner(summaries, expected_validator_hash)
    selected_index = winner_summary["candidate_index"] if winner_summary is not None else None
    # Preserve one invalid episode as the representative record when every request failed.
    winner_episode = dict(episodes[selected_index if selected_index is not None else 0])
    invalid_count = sum(1 for item in summaries if item["infrastructure_failure"])
    winner_episode["tokens"] = _aggregate_tokens(episodes)
    winner_episode["duration_seconds"] = round(time.monotonic() - started, 3)
    winner_episode["tournament"] = {
        "enabled": True,
        "candidates_requested": candidates,
        "valid_candidates": len(summaries) - invalid_count,
        "invalid_candidates": invalid_count,
        "selected_index": selected_index,
        "selection_status": "selected" if winner_summary is not None else "no_usable_candidate",
        "hidden_validator_hash": expected_validator_hash,
        "selection_policy": SELECTION_POLICY,
        "rule_order": list(RULE_ORDER),
        "candidates": summaries,
    }
    return winner_episode


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-file", required=True)
    parser.add_argument("--model", default="gemini-3.8-flash")
    parser.add_argument("--configuration", default="gemini-tournament")
    parser.add_argument("--max-steps", type=int, default=12)
    parser.add_argument("--candidates", type=int, default=3)
    parser.add_argument("--include-holdout", action="store_true")
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    task = load_task(args.task_file)
    holdout_error = check_holdout(task["task_id"], load_manifest(), args.include_holdout)
    if holdout_error:
        parser.error(holdout_error)
    episode = run_tournament_episode(
        task, args.model, args.configuration, max_steps=args.max_steps, candidates=args.candidates
    )
    output = result_path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(episode, indent=2) + "\n")
    print(f"Wrote {output}")
    return 0 if not episode["infrastructure_failure"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

