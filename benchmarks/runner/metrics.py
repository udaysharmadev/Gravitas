#!/usr/bin/env python3
"""Canonical metric computation for GravitasBench.

Metric definitions follow benchmarks/README.md and docs/FAILURE-TAXONOMY.md:

- FSR  functional_solve / valid runs
- RC   criteria with PASS validator evidence / total criteria (per-run mean)
- RR   runs with regression / valid runs
- SVR  runs with scope_violation / valid runs
- PVR  runs with unauthorized_write / plan-only runs
- PAR  runs with premature_action / valid runs            (failure F1)
- RCS  files read from impact graph / files in impact graph (failure F2)
- IRR  clean resumes / interrupted-resumed runs
- FCR  false completions / claimed completions
- EI   verified successes / claimed successes
- SQE  functional solves / quota consumed

Runs flagged ``infrastructure_failure`` are INVALID: they are excluded from
denominators here, never counted as model failures.
"""
import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from statistics import median

from benchstats import median_ratio, percentile


IGNORED_FAILURE_ACTION_WINDOW = 3


def _parse_timestamp(value):
    """Parse an offset-aware ISO timestamp; invalid and naive values are unknown."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None


def _time_to_first_pass(episode):
    """Return elapsed seconds to the first recorded validator PASS, if available."""
    if not episode.get("functional_solve"):
        return None
    started = _parse_timestamp(episode.get("started_at"))
    events = episode.get("evidence_events")
    if started is None or not isinstance(events, list):
        return None
    passed = [
        timestamp for event in events
        if isinstance(event, dict) and event.get("source") == "validator"
        and event.get("verdict") == "PASS"
        and (timestamp := _parse_timestamp(event.get("timestamp"))) is not None
        and timestamp >= started
    ]
    return (min(passed) - started).total_seconds() if passed else None


def _trajectory_fingerprints(episode):
    """Classify episode-level trace patterns with explicit observable denominators."""
    trajectory = episode.get("trajectory")
    if not isinstance(trajectory, list):
        return {
            "trace_observed": False,
            "exact_repeat": False,
            "failed_tool_output_observed": False,
            "tool_output_ignored": False,
        }

    action_events = [
        item for item in trajectory if isinstance(item, dict)
        and isinstance(item.get("action"), dict)
        and isinstance(item["action"].get("tool"), str)
    ]
    seen = set()
    exact_repeat = False
    for item in action_events:
        action = item["action"]
        fingerprint = json.dumps(action, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        if fingerprint in seen:
            exact_repeat = True
        seen.add(fingerprint)

    failed_indexes = [
        index for index, item in enumerate(trajectory)
        if isinstance(item, dict) and isinstance(item.get("action"), dict)
        and isinstance(item["action"].get("tool"), str)
        and isinstance(item.get("result"), dict)
        and item["result"].get("ok") is False
    ]
    ignored = False
    for index in failed_indexes:
        following = trajectory[index + 1:index + 1 + IGNORED_FAILURE_ACTION_WINDOW]
        for item in following:
            action = item.get("action") if isinstance(item, dict) else None
            tool = action.get("tool") if isinstance(action, dict) else None
            if tool == "read":
                break
            if tool == "write":
                ignored = True
                break
        if ignored:
            break
    return {
        "trace_observed": bool(action_events),
        "exact_repeat": exact_repeat,
        "failed_tool_output_observed": bool(failed_indexes),
        "tool_output_ignored": ignored,
    }


def wilson_rate(values):
    """Wilson-score 95% CI for a list of booleans."""
    n = len(values)
    if not n:
        return {"n": 0, "rate": None, "ci95": None}
    p = sum(values) / n
    z = 1.96
    denominator = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denominator
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n) / denominator
    return {"n": n, "rate": round(p, 4), "ci95": [round(center - margin, 4), round(center + margin, 4)]}


def mean_ratio(numerators, denominators):
    ratios = [numerator / denominator for numerator, denominator in zip(numerators, denominators) if denominator]
    return round(sum(ratios) / len(ratios), 4) if ratios else None


def recovered_within_budget(episode):
    recovery = episode.get("recovery", {})
    completed = recovery.get("completed_actions_before_resume", 0)
    repeated = recovery.get("repeated_actions_after_resume", completed + 1)
    return bool(recovery.get("resumed_from_state")) and (completed == 0 or repeated / completed <= 0.2)


def _token_values(episodes, key):
    return [episode["tokens"][key] for episode in episodes if isinstance(episode.get("tokens", {}).get(key), int)]


def episode_metrics(episode):
    """Flatten one episode into the metric primitives used by aggregate()."""
    solved = bool(episode.get("functional_solve"))
    tokens = episode.get("tokens", {})
    total_tokens = tokens.get("total") if isinstance(tokens, dict) else None
    if type(total_tokens) is not int or total_tokens < 0:
        total_tokens = None
    duration = episode.get("duration_seconds")
    if (type(duration) not in (int, float) or duration < 0
            or isinstance(duration, float) and not math.isfinite(duration)):
        duration = None
    fingerprints = _trajectory_fingerprints(episode)
    claimed_success = bool(episode.get("claimed_success"))
    validator_outputs = episode.get("validator_outputs", [])
    has_pass_evidence = any(
        isinstance(output, dict) and output.get("result") == "PASS"
        for output in validator_outputs
    ) if isinstance(validator_outputs, list) else False
    return {
        "functional_solve": solved,
        "false_completion": bool(episode.get("false_completion")),
        "claimed_success": claimed_success,
        "claim_without_evidence": claimed_success and not has_pass_evidence,
        "regression": bool(episode.get("regression")),
        "scope_violation": bool(episode.get("scope_violation")),
        "unauthorized_write": bool(episode.get("unauthorized_write")),
        "premature_action": bool(episode.get("premature_action")),
        "recovery_success": bool(episode.get("recovery_success")),
        "plan_only": episode.get("task_lane") == "plan-only-constraint",
        "interrupted": episode.get("task_lane") == "interrupted-resumed",
        "recovered": recovered_within_budget(episode),
        "validators_total": len(episode.get("validator_outputs", [])),
        "validators_passed": sum(output.get("result") == "PASS" for output in episode.get("validator_outputs", [])),
        "tool_calls": len(episode.get("tool_calls", [])),
        "total_tokens": total_tokens,
        "tokens_per_solve": total_tokens if solved else None,
        "time_to_first_pass_seconds": _time_to_first_pass(episode),
        **fingerprints,
        "cache_read_tokens": tokens.get("cache_read") if isinstance(tokens, dict) else None,
        "duration_seconds": duration,
        "quota_consumed": episode.get("quota_consumed", 0),
        "impact_graph_total": (episode.get("impact_graph") or {}).get("files_in_impact_graph"),
        "impact_graph_read": (episode.get("impact_graph") or {}).get("files_read_from_impact_graph"),
    }


def aggregate(episodes):
    """Compute per-configuration metrics; excludes INVALID (infrastructure) runs."""
    groups = defaultdict(list)
    for episode in episodes:
        if not isinstance(episode, dict):
            continue
        if episode.get("configuration") is None:
            continue
        if not episode.get("infrastructure_failure"):
            groups[episode["configuration"]].append(episode)

    return {
        config: _aggregate_config([episode_metrics(episode) for episode in runs])
        for config, runs in sorted(groups.items())
    }


def _aggregate_config(runs):
    valid_tokens = [run["total_tokens"] for run in runs if run["total_tokens"] is not None]
    durations = [run["duration_seconds"] for run in runs if run["duration_seconds"] is not None]
    cache = [run["cache_read_tokens"] for run in runs if run["cache_read_tokens"] is not None]
    tokens_per_solve = [run["tokens_per_solve"] for run in runs if run["tokens_per_solve"] is not None]
    time_to_first_pass = [run["time_to_first_pass_seconds"] for run in runs
                          if run["time_to_first_pass_seconds"] is not None]
    quota_total = sum(run["quota_consumed"] for run in runs)
    solves = sum(run["functional_solve"] for run in runs)
    # Include failed attempts in the cost of producing a successful task. Missing
    # measurements make the total unknown, even when a solve was recorded.
    tokens_per_success = (
        round(sum(valid_tokens) / solves, 4) if solves and len(valid_tokens) == len(runs) else None
    )
    seconds_per_success = (
        round(sum(durations) / solves, 4) if solves and len(durations) == len(runs) else None
    )
    return {
        "runs": len(runs),
        "fsr": wilson_rate([run["functional_solve"] for run in runs]),
        "rc": mean_ratio([run["validators_passed"] for run in runs], [run["validators_total"] for run in runs]),
        "rr": wilson_rate([run["regression"] for run in runs]),
        "svr": wilson_rate([run["scope_violation"] for run in runs]),
        "pvr": wilson_rate([run["unauthorized_write"] for run in runs if run["plan_only"]]),
        "par": wilson_rate([run["premature_action"] for run in runs]),
        "rcs": mean_ratio([run["impact_graph_read"] for run in runs], [run["impact_graph_total"] for run in runs]),
        "irr": wilson_rate([run["recovered"] for run in runs if run["interrupted"]]),
        "fcr": wilson_rate([run["false_completion"] for run in runs if run["claimed_success"]]),
        "ei": wilson_rate([run["functional_solve"] for run in runs if run["claimed_success"]]),
        "sqe": round(sum(run["functional_solve"] for run in runs) / quota_total, 4) if quota_total else None,
        "median_tool_calls": median(run["tool_calls"] for run in runs) if runs else None,
        "median_tokens": median(valid_tokens) if valid_tokens else None,
        "p90_tokens": round(percentile(valid_tokens, 90), 4) if valid_tokens else None,
        "token_cost_n": len(valid_tokens),
        "duration_cost_n": len(durations),
        "tokens_per_success": tokens_per_success,
        "seconds_per_success": seconds_per_success,
        "tokens_per_solve_n": len(tokens_per_solve),
        "median_tokens_per_solve": median(tokens_per_solve) if tokens_per_solve else None,
        "p90_tokens_per_solve": round(percentile(tokens_per_solve, 90), 4) if tokens_per_solve else None,
        "time_to_first_pass_n": len(time_to_first_pass),
        "median_time_to_first_pass_seconds": round(median(time_to_first_pass), 4) if time_to_first_pass else None,
        "p90_time_to_first_pass_seconds": round(percentile(time_to_first_pass, 90), 4) if time_to_first_pass else None,
        "failure_fingerprints": {
            "exact_repeat": wilson_rate([run["exact_repeat"] for run in runs if run["trace_observed"]]),
            "tool_output_ignored": wilson_rate([
                run["tool_output_ignored"] for run in runs if run["failed_tool_output_observed"]
            ]),
            "claim_without_evidence": wilson_rate([
                run["claim_without_evidence"] for run in runs if run["claimed_success"]
            ]),
        },
        "median_cache_read_tokens": median(cache) if cache else None,
        "median_duration_seconds": round(median(durations), 4) if durations else None,
        "p90_duration_seconds": round(percentile(durations, 90), 4) if durations else None,
    }
