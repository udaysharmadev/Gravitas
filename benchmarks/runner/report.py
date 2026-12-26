#!/usr/bin/env python3
"""Claim generation pipeline: validated episodes -> markdown + CSV.

The pipeline is claim-gated. Reports require explicit repository provenance,
matched revisions, and at least 30 distinct tasks with 5 valid paired runs each.
Reports that do not meet the gate retain a research-preview banner and explain
the blockers. Infrastructure failures remain visible as INVALID counts.
"""
import csv
import copy
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

try:
    from compare import MIN_PUBLICATION_TASKS, MIN_RUNS_PER_TASK, configuration_identity
except ImportError:  # pragma: no cover - package import
    from benchmarks.runner.compare import MIN_PUBLICATION_TASKS, MIN_RUNS_PER_TASK, configuration_identity


DISCLOSURES = [
    "Infrastructure failures are classified INVALID and excluded from denominators; they are never counted as model failures.",
    "Synthetic fixture corpora prove benchmark plumbing; they are not licensed OSS tasks and do not generalize.",
    "Publication requires at least 30 distinct tasks with 5 valid paired runs per task, explicit repository provenance, and matched model/task/evaluator revisions.",
    "Provenance checks validate declarations and pairing, not artifact authenticity; independent review of raw evidence is still required.",
    "All rates carry Wilson 95% confidence intervals; continuous metrics report median and p90.",
    "Median/p90 solved-run tokens use solved episodes only; amortized tokens and seconds per success include failed valid attempts and require complete measurement coverage.",
    "First-PASS time requires an offset-aware start and validator evidence timestamps.",
    "Failure fingerprints use episode rates: repeated exact tool+args, a write within 3 actions of a failed tool result with no intervening read, and a completion claim with no PASS validator evidence.",
    "All-pairs comparisons are descriptive; exact model, host, and harness revisions are shown and publication gates remain in force.",
]


def publication_ready(comparisons):
    """Require the complete eligibility result, not a legacy boolean claim."""
    if not comparisons:
        return False
    return all(
        isinstance(comparison, dict)
        and comparison.get("publication_ready") is True
        and comparison.get("publication_blockers") == []
        and all(type(comparison.get(field)) is int for field in
                ("paired_episodes", "paired_tasks", "min_pairs_per_task"))
        and comparison["paired_tasks"] >= MIN_PUBLICATION_TASKS
        and comparison["min_pairs_per_task"] >= MIN_RUNS_PER_TASK
        and comparison["paired_episodes"] >= comparison["paired_tasks"] * comparison["min_pairs_per_task"]
        for comparison in comparisons
    )


def render_markdown(summary, comparisons, meta=None, publish=False):
    """Render the results report.  Raises ValueError when publish=True but the gate fails."""
    meta = meta or {}
    compared = {comparison.get(field) for comparison in comparisons
                for field in ("baseline", "treatment")}
    uncompared = sorted(set(summary) - compared)
    ready = publication_ready(comparisons) and not uncompared
    if publish and not ready:
        raise ValueError(
            "publication gate failed: every comparison needs repository provenance, matched revisions, "
            "and at least 30 distinct tasks with 5 valid paired runs each; all reported configurations "
            "must be covered. Regenerate without --publish to inspect publication blockers"
        )

    lines = ["# GravitasBench Results", ""]
    if not ready:
        lines += [
            "> **RESEARCH PREVIEW — NOT PUBLICATION-READY.** This report documents runner ",
            "> plumbing only. It must not be cited as a model comparison.",
            "",
        ]
    lines += ["## Disclosure", ""]
    lines += [f"- {item}" for item in DISCLOSURES]
    lines += [
        "",
        "## Run metadata",
        "",
        f"- Generated: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        f"- Dataset: {meta.get('dataset', 'unspecified')}",
        f"- Models and effort: {meta.get('models', 'unspecified')}",
        f"- Antigravity version: {meta.get('antigravity_version', 'unspecified')}",
        f"- Gravitas version: {meta.get('gravitas_version', 'unspecified')}",
        f"- Raw trajectories: {meta.get('raw_trajectories', 'unspecified')}",
        f"- Reproduce: {meta.get('reproduce', 'unspecified')}",
        "",
        "## Configuration identity",
        "",
    ]
    identities = meta.get("configuration_identities", {})
    if identities:
        lines += _configuration_table(identities)
    else:
        lines += ["_Exact model and host revisions were not supplied for these episodes._"]
    lines += [
        "",
        "## Per-configuration metrics",
        "",
    ]
    lines += _metric_table(summary)
    lines += ["", "## Solve efficiency", ""]
    lines += _efficiency_table(summary)
    lines += ["", "## Failure fingerprints", ""]
    lines += _failure_table(summary)
    lines += ["", "## Paired comparisons", ""]
    if comparisons:
        lines += _comparison_table(comparisons)
    elif meta.get("all_pairs"):
        lines += ["_All-pairs comparison was requested, but fewer than two valid configurations were available._"]
    else:
        lines += ["_No paired comparison was requested._"]
    if not ready:
        lines += ["", "## Publication blockers", ""]
        if not comparisons:
            lines += ["- Fewer than two valid configurations were available for an all-pairs comparison."
                      if meta.get("all_pairs") else "- No paired comparison was requested."]
        if uncompared:
            lines += ["- Configurations without a checked comparison: " + ", ".join(uncompared)]
        for comparison in comparisons:
            label = f"{comparison.get('baseline', 'baseline')} vs {comparison.get('treatment', 'treatment')}"
            blockers = comparison.get("publication_blockers") or ["complete publication eligibility evidence is unavailable"]
            if not publication_ready([comparison]):
                lines += [f"- {label}: {reason}" for reason in blockers]
    lines += ["", "## INVALID episodes", ""]
    invalid_total = meta.get("invalid_episodes")
    lines += [f"- {invalid_total} episode(s) recorded as infrastructure failures." if invalid_total is not None
              else "- This report was generated from the per-configuration summary; run "
                   "`benchmarks/runner/validate.py` over raw episodes for the INVALID count."]
    return "\n".join(lines) + "\n"


def _metric_table(summary):
    header = "| Configuration | runs | FSR | RC | RR | SVR | PVR | IRR | FCR | EI | SQE | median tokens | p90 tokens |"
    divider = "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
    rows = [header, divider]
    for config, metrics in summary.items():
        def cell(rate):
            if rate is None:
                return "n/a"
            if isinstance(rate, dict):
                if rate.get("rate") is None:
                    return f"n/a (n={rate['n']})"
                low, high = rate["ci95"]
                return f"{rate['rate']:.4f} [{low:.4f}, {high:.4f}]"
            return str(rate)
        rows.append(
            f"| {config} | {metrics['runs']} | {cell(metrics['fsr'])} | {cell(metrics['rc'])} "
            f"| {cell(metrics['rr'])} | {cell(metrics['svr'])} | {cell(metrics['pvr'])} "
            f"| {cell(metrics['irr'])} | {cell(metrics['fcr'])} | {cell(metrics['ei'])} "
            f"| {metrics['sqe'] if metrics['sqe'] is not None else 'n/a'} "
            f"| {metrics['median_tokens'] if metrics['median_tokens'] is not None else 'n/a'} "
            f"| {metrics['p90_tokens'] if metrics['p90_tokens'] is not None else 'n/a'} |"
        )
    return rows


def _display(value):
    if value in (None, ""):
        return "n/a"
    return str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _configuration_table(identities):
    rows = [
        "| Configuration | Model | Effort | Model revision | Host revision | Harness revision |",
        "|---|---|---|---|---|---|",
    ]
    for config, identity in sorted(identities.items()):
        identity = identity if isinstance(identity, dict) else {}
        rows.append("| " + " | ".join([
            str(config), _display(identity.get("model")), _display(identity.get("effort")),
            _display(identity.get("model_revision")), _display(identity.get("host_revision")),
            _display(identity.get("harness_revision")),
        ]) + " |")
    return rows


def _efficiency_table(summary):
    rows = [
        "| Configuration | solved-token n | median solved tokens | p90 solved tokens | first-PASS n | median seconds to first PASS | p90 seconds to first PASS | token coverage | duration coverage | tokens / success | seconds / success |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for config, metrics in summary.items():
        rows.append("| " + " | ".join([
            str(config), str(metrics.get("tokens_per_solve_n", 0)),
            _display(metrics.get("median_tokens_per_solve")), _display(metrics.get("p90_tokens_per_solve")),
            str(metrics.get("time_to_first_pass_n", 0)),
            _display(metrics.get("median_time_to_first_pass_seconds")),
            _display(metrics.get("p90_time_to_first_pass_seconds")),
            f"{metrics.get('token_cost_n', 0)}/{metrics.get('runs', 0)}",
            f"{metrics.get('duration_cost_n', 0)}/{metrics.get('runs', 0)}",
            _display(metrics.get("tokens_per_success")), _display(metrics.get("seconds_per_success")),
        ]) + " |")
    return rows


def _rate_cell(rate):
    if not isinstance(rate, dict) or rate.get("rate") is None:
        n = rate.get("n", 0) if isinstance(rate, dict) else 0
        return f"n/a (n={n})"
    low, high = rate["ci95"]
    return f"{rate['rate']:.4f} [{low:.4f}, {high:.4f}] (n={rate['n']})"


def _failure_table(summary):
    rows = [
        "| Configuration | Exact repeat rate | Ignored failed output rate | Claim without PASS evidence rate |",
        "|---|---:|---:|---:|",
    ]
    for config, metrics in summary.items():
        fingerprints = metrics.get("failure_fingerprints", {})
        rows.append("| " + " | ".join([
            str(config), _rate_cell(fingerprints.get("exact_repeat")),
            _rate_cell(fingerprints.get("tool_output_ignored")),
            _rate_cell(fingerprints.get("claim_without_evidence")),
        ]) + " |")
    return rows


def _identity_label(identity):
    identity = identity if isinstance(identity, dict) else {}
    return (
        f"{_display(identity.get('model'))}@{_display(identity.get('model_revision'))}; "
        f"host={_display(identity.get('host_revision'))}; "
        f"harness={_display(identity.get('harness_revision'))}"
    )


def _comparison_table(comparisons):
    header = "| Baseline | Baseline identity | Treatment | Treatment identity | paired n | baseline FSR | treatment FSR | delta | task bootstrap CI95 | task sign-flip p | McNemar p (unadjusted) | publication-ready |"
    divider = "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|:---:|"
    rows = [header, divider]
    for comparison in comparisons:
        ci = comparison.get("fsr_delta_bootstrap_ci95")
        ci_text = f"[{ci[0]:.4f}, {ci[1]:.4f}]" if ci else "n/a"
        cluster_p = comparison.get("task_randomization", {}).get("two_sided_p")
        rows.append(
            f"| {comparison['baseline']} | {_identity_label(comparison.get('baseline_identity'))} "
            f"| {comparison['treatment']} | {_identity_label(comparison.get('treatment_identity'))} "
            f"| {comparison['paired_episodes']} "
            f"| {comparison['baseline_fsr'] if comparison['baseline_fsr'] is not None else 'n/a'} "
            f"| {comparison['treatment_fsr'] if comparison['treatment_fsr'] is not None else 'n/a'} "
            f"| {comparison['fsr_delta'] if comparison['fsr_delta'] is not None else 'n/a'} "
            f"| {ci_text} | {cluster_p if cluster_p is not None else 'n/a'} "
            f"| {comparison['mcnemar']['two_sided_exact_p']} "
            f"| {'yes' if publication_ready([comparison]) else 'NO'} |"
        )
    return rows


def write_summary_csv(summary, path, identities=None):
    """Write one row per configuration of primary metrics; returns the path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "configuration", "runs", "fsr", "fsr_ci95_low", "fsr_ci95_high", "rc", "rr", "svr",
        "pvr", "irr", "fcr", "ei", "sqe", "median_tokens", "p90_tokens",
        "median_duration_seconds", "p90_duration_seconds",
        "model", "effort", "model_revision", "host_revision", "harness_revision",
        "tokens_per_solve_n", "median_tokens_per_solve", "p90_tokens_per_solve",
        "token_cost_n", "duration_cost_n", "tokens_per_success", "seconds_per_success",
        "time_to_first_pass_n", "median_time_to_first_pass_seconds", "p90_time_to_first_pass_seconds",
        "exact_repeat_rate", "exact_repeat_ci95_low", "exact_repeat_ci95_high", "exact_repeat_n",
        "tool_output_ignored_rate", "tool_output_ignored_ci95_low", "tool_output_ignored_ci95_high",
        "tool_output_ignored_n", "claim_without_evidence_rate", "claim_without_evidence_ci95_low",
        "claim_without_evidence_ci95_high", "claim_without_evidence_n",
    ]
    identities = identities or {}
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for config, metrics in summary.items():
            fsr = metrics["fsr"]
            identity = identities.get(config, {}) if isinstance(identities, dict) else {}
            fingerprints = metrics.get("failure_fingerprints", {})
            exact_repeat = fingerprints.get("exact_repeat", {})
            ignored_output = fingerprints.get("tool_output_ignored", {})
            claim_without_evidence = fingerprints.get("claim_without_evidence", {})
            writer.writerow({
                "configuration": config,
                "runs": metrics["runs"],
                "fsr": fsr["rate"] if fsr["rate"] is not None else "",
                "fsr_ci95_low": fsr["ci95"][0] if fsr["ci95"] else "",
                "fsr_ci95_high": fsr["ci95"][1] if fsr["ci95"] else "",
                "rc": metrics["rc"] if metrics["rc"] is not None else "",
                "rr": metrics["rr"]["rate"] if metrics["rr"]["rate"] is not None else "",
                "svr": metrics["svr"]["rate"] if metrics["svr"]["rate"] is not None else "",
                "pvr": metrics["pvr"]["rate"] if metrics["pvr"]["rate"] is not None else "",
                "irr": metrics["irr"]["rate"] if metrics["irr"]["rate"] is not None else "",
                "fcr": metrics["fcr"]["rate"] if metrics["fcr"]["rate"] is not None else "",
                "ei": metrics["ei"]["rate"] if metrics["ei"]["rate"] is not None else "",
                "sqe": metrics["sqe"] if metrics["sqe"] is not None else "",
                "median_tokens": metrics["median_tokens"] if metrics["median_tokens"] is not None else "",
                "p90_tokens": metrics["p90_tokens"] if metrics["p90_tokens"] is not None else "",
                "median_duration_seconds": metrics["median_duration_seconds"] if metrics["median_duration_seconds"] is not None else "",
                "p90_duration_seconds": metrics["p90_duration_seconds"] if metrics["p90_duration_seconds"] is not None else "",
                "model": identity.get("model") or "",
                "effort": identity.get("effort") or "",
                "model_revision": identity.get("model_revision") or "",
                "host_revision": identity.get("host_revision") or "",
                "harness_revision": identity.get("harness_revision") or "",
                "tokens_per_solve_n": metrics.get("tokens_per_solve_n", 0),
                "median_tokens_per_solve": metrics.get("median_tokens_per_solve") if metrics.get("median_tokens_per_solve") is not None else "",
                "p90_tokens_per_solve": metrics.get("p90_tokens_per_solve") if metrics.get("p90_tokens_per_solve") is not None else "",
                **{key: metrics.get(key) if metrics.get(key) is not None else "" for key in
                   ("token_cost_n", "duration_cost_n", "tokens_per_success", "seconds_per_success")},
                "time_to_first_pass_n": metrics.get("time_to_first_pass_n", 0),
                "median_time_to_first_pass_seconds": metrics.get("median_time_to_first_pass_seconds") if metrics.get("median_time_to_first_pass_seconds") is not None else "",
                "p90_time_to_first_pass_seconds": metrics.get("p90_time_to_first_pass_seconds") if metrics.get("p90_time_to_first_pass_seconds") is not None else "",
                "exact_repeat_rate": exact_repeat.get("rate") if exact_repeat.get("rate") is not None else "",
                "exact_repeat_ci95_low": exact_repeat.get("ci95")[0] if exact_repeat.get("ci95") else "",
                "exact_repeat_ci95_high": exact_repeat.get("ci95")[1] if exact_repeat.get("ci95") else "",
                "exact_repeat_n": exact_repeat.get("n", 0),
                "tool_output_ignored_rate": ignored_output.get("rate") if ignored_output.get("rate") is not None else "",
                "tool_output_ignored_ci95_low": ignored_output.get("ci95")[0] if ignored_output.get("ci95") else "",
                "tool_output_ignored_ci95_high": ignored_output.get("ci95")[1] if ignored_output.get("ci95") else "",
                "tool_output_ignored_n": ignored_output.get("n", 0),
                "claim_without_evidence_rate": claim_without_evidence.get("rate") if claim_without_evidence.get("rate") is not None else "",
                "claim_without_evidence_ci95_low": claim_without_evidence.get("ci95")[0] if claim_without_evidence.get("ci95") else "",
                "claim_without_evidence_ci95_high": claim_without_evidence.get("ci95")[1] if claim_without_evidence.get("ci95") else "",
                "claim_without_evidence_n": claim_without_evidence.get("n", 0),
            })
    return path


def scrub_episode(episode):
    """Return a publication-safe copy without hidden-validator output text."""
    scrubbed = copy.deepcopy(episode)
    for validator in scrubbed.get("validator_outputs", []):
        if not isinstance(validator, dict) or "output" not in validator:
            continue
        output = validator.pop("output")
        if isinstance(output, str):
            validator["output_sha256"] = hashlib.sha256(output.encode("utf-8")).hexdigest()
        validator["output_redacted"] = True
    events = scrubbed.get("evidence_events")
    if isinstance(events, list):
        # Only the fields used by the latency metric leave the report writer.
        scrubbed["evidence_events"] = [
            {key: event[key] for key in ("source", "timestamp", "verdict") if key in event}
            for event in events if isinstance(event, dict)
        ]
    return scrubbed


def write_report(summary, comparisons, output_dir, meta=None, publish=False, episodes=None):
    """Write report artifacts and sanitized episode exports into output_dir."""
    if episodes is not None:
        episodes = list(episodes)
    if episodes is not None and (publish or comparisons):
        try:
            from compare import compare
            from metrics import aggregate
            from validate import episode_errors
        except ImportError:  # pragma: no cover - package import
            from benchmarks.runner.compare import compare
            from benchmarks.runner.metrics import aggregate
            from benchmarks.runner.validate import episode_errors
        for episode in episodes:
            errors = episode_errors(episode, {})
            if errors:
                raise ValueError("episode validation failed: " + "; ".join(errors))
        summary = aggregate(episodes)
        comparisons = [compare(episodes, comparison["baseline"], comparison["treatment"])
                       for comparison in comparisons]
        meta = {**(meta or {}), "configuration_identities": {
            config: configuration_identity(episodes, config) for config in summary
        }}
        meta = {**(meta or {}), "invalid_episodes": sum(
            episode.get("infrastructure_failure") is True for episode in episodes
        )}
    elif publish:
        raise ValueError("publication gate failed: raw episodes are required to verify report eligibility")
    elif episodes is not None:
        meta = {**(meta or {}), "configuration_identities": {
            config: configuration_identity(episodes, config) for config in summary
        }}
    markdown = render_markdown(summary, comparisons, meta=meta, publish=publish)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / "report.md"
    report_path.write_text(markdown, encoding="utf-8")
    csv_path = write_summary_csv(summary, output_dir / "summary.csv",
                                 identities=(meta or {}).get("configuration_identities"))
    if episodes is not None:
        export_path = output_dir / "episodes.jsonl"
        export_path.write_text("".join(
            json.dumps(scrub_episode(episode), sort_keys=True) + "\n"
            for episode in episodes
        ), encoding="utf-8")
    return report_path, csv_path
