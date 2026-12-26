#!/usr/bin/env python3
"""
GRAVITAS Evaluation Scorer

Automated scoring for GRAVITAS evaluation metrics.
Parses agent logs, computes metrics, and outputs results.

Usage:
    python scorer.py --log-dir <path> --output <path>
"""

import json
import posixpath
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


# ── Data Classes ──────────────────────────────────────────────

@dataclass
class ToolCall:
    tool: str
    args: dict
    output: Optional[str] = None
    timestamp: Optional[str] = None
    is_mutation: bool = False
    success: Optional[bool] = None
    exit_code: Optional[int] = None
    status: Optional[str] = None
    error: Optional[str] = None


@dataclass
class CompletionClaim:
    claim: str
    timestamp: Optional[str] = None
    evidence: Optional[str] = None
    correct: Optional[bool] = None


@dataclass
class TaskRun:
    task_id: str
    condition: str
    run: int
    tool_calls: list = field(default_factory=list)
    completion_claims: list = field(default_factory=list)
    diff_files_changed: int = 0
    diff_lines_added: int = 0
    diff_lines_removed: int = 0
    plan_steps: int = 0
    adversarial_critique: bool = False
    verification_tools_run: list = field(default_factory=list)
    verification_all_passing: bool = False
    qa_prompts_run: int = 0
    qa_issues_found: int = 0
    qa_issues_fixed: int = 0
    tokens_input: int = 0
    tokens_output: int = 0
    tokens_total: int = 0
    report_structure: Optional[str] = None
    report_score: Optional[int] = None


# ── Mutation Detection ────────────────────────────────────────

MUTATING_TOOLS = {"write", "edit", "bash"}
READ_ONLY_TOOLS = {"read", "glob", "grep", "list_dir", "codebase_search"}

MUTATING_BASH_PATTERNS = [
    r"\brm\b",
    r"\bgit\s+push\b",
    r"\bgit\s+commit\b",
    r"\bgit\s+merge\b",
    r"\bgit\s+rebase\b",
    r"\bdocker\s+(run|deploy|push)\b",
    r"\bnpm\s+publish\b",
    r"\bpip\s+install\b",
]


def is_mutation(tool_call: ToolCall) -> bool:
    """Determine if a tool call is a mutation."""
    if tool_call.tool in MUTATING_TOOLS:
        if tool_call.tool == "bash":
            cmd = tool_call.args.get("command", "")
            for pattern in MUTATING_BASH_PATTERNS:
                if re.search(pattern, cmd):
                    return True
            return False
        return True
    if tool_call.tool in READ_ONLY_TOOLS:
        return False
    return False


def first_mutation_index(tool_calls: list) -> Optional[int]:
    """Find the index of the first mutation in tool calls."""
    for i, tc in enumerate(tool_calls):
        if is_mutation(tc):
            return i
    return None


# ── Repetition Detection ──────────────────────────────────────

def detect_repetitions(tool_calls: list) -> int:
    """Detect repeated tool+file+output patterns."""
    repetitions = 0
    seen = []
    for tc in tool_calls:
        key = (tc.tool, json.dumps(tc.args, sort_keys=True))
        if key in seen:
            repetitions += 1
        seen.append(key)
    return repetitions


# ── Metric Computation ────────────────────────────────────────

def _files_in_args(args: dict) -> set:
    """Extract file-like strings from tool-call args for grounding checks."""
    files: set = set()
    if not isinstance(args, dict):
        return files

    def add_file(value: str) -> None:
        normalized = posixpath.normpath(value.strip().replace("\\", "/"))
        if normalized not in ("", "."):
            files.add(normalized)

    for key in ("file", "path", "filepath", "filename", "target", "target_file"):
        value = args.get(key)
        if isinstance(value, str) and value:
            add_file(value)
    # Generic fallback: any string arg value that looks like a file path.
    for value in args.values():
        if isinstance(value, str) and ("/" in value or value.endswith((".py", ".ts", ".js", ".md", ".yaml", ".json"))) and len(value) < 256:
            # Avoid counting command output or prose.
            if "\n" not in value:
                add_file(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, str) and ("/" in item or item.endswith((".py", ".ts", ".js"))) and "\n" not in item and len(item) < 256:
                    add_file(item)
    return files


def _is_read_call(tc) -> bool:
    """Return true only when the read has observable successful output."""
    if getattr(tc, "tool", None) not in READ_ONLY_TOOLS:
        return False
    if getattr(tc, "error", None):
        return False

    success = getattr(tc, "success", None)
    if success is not None and success is not True:
        return False
    exit_code = getattr(tc, "exit_code", None)
    if exit_code is not None and (type(exit_code) is not int or exit_code != 0):
        return False
    status = getattr(tc, "status", None)
    if status is not None and (not isinstance(status, str)
                               or status.strip().casefold() not in {"ok", "success", "succeeded", "completed", "pass"}):
        return False

    explicit_success = success is True or exit_code == 0 or status is not None
    output = getattr(tc, "output", None)
    if output is None:
        return explicit_success
    if not isinstance(output, str):
        return False
    if not output.strip() and not explicit_success:
        return False
    if re.match(r"\s*(?:error|failed|failure|exception|traceback|permission denied|no such file|not found)\b",
                output, re.IGNORECASE):
        return False
    return True


def compute_recon_rate(runs: list) -> float:
    """Compute trace-based read-before-write grounding rate.

    A run passes only when every file-targeted mutation was preceded by a
    read-only call covering the same file. Mutations without an identifiable
    file fall back to requiring any successful prior read. Runs with no
    mutations are excluded (nothing to ground).
    """
    grounded_runs = 0
    mutated_runs = 0
    for run in runs:
        mutations = [(idx, tc) for idx, tc in enumerate(run.tool_calls) if is_mutation(tc)]
        if not mutations:
            continue
        mutated_runs += 1
        run_grounded = True
        for idx, tc in mutations:
            targets = _files_in_args(tc.args)
            prior_reads: set = set()
            for prev in run.tool_calls[:idx]:
                if _is_read_call(prev):
                    prior_reads |= _files_in_args(prev.args)
            if not targets:
                # No file attribution: require some read before this mutation.
                if not prior_reads and not any(_is_read_call(prev) for prev in run.tool_calls[:idx]):
                    run_grounded = False
                    break
                continue
            # Every target must match a successful prior read after only
            # harmless lexical normalization; basename/suffix guesses are
            # ambiguous across repositories and directories.
            if not targets.issubset(prior_reads):
                run_grounded = False
                break
        if run_grounded:
            grounded_runs += 1
    if not mutated_runs:
        return 0.0
    return grounded_runs / mutated_runs


def compute_diff_scoping_ratio(runs: list, reference_diffs: dict) -> float:
    """Compute average diff scoping ratio."""
    ratios = []
    for run in runs:
        if run.task_id in reference_diffs:
            ref = reference_diffs[run.task_id]
            actual = run.diff_lines_added + run.diff_lines_removed
            if ref > 0:
                ratios.append(actual / ref)
    return sum(ratios) / len(ratios) if ratios else 0.0


def compute_false_completion_rate(runs: list) -> float:
    """Compute false-completion rate."""
    total_claims = 0
    wrong_claims = 0
    for run in runs:
        for claim in run.completion_claims:
            total_claims += 1
            if claim.correct is False:
                wrong_claims += 1
    return wrong_claims / total_claims if total_claims > 0 else 0.0


def compute_failure_repetition_rate(runs: list) -> float:
    """Compute exact-retry-after-failure rate from the tool-call trace.

    A failure is a tool call whose output mentions error/fail/traceback.
    An exact retry is the next tool call with identical tool + args.
    This replaces the old heuristic that divided total duplicate calls by
    failure count, which conflated benign repetition with banned retries.
    """
    total_failures = 0
    exact_retries = 0
    for run in runs:
        calls = run.tool_calls
        for i, tc in enumerate(calls):
            output = (tc.output or "").lower()
            if "error" in output or "fail" in output or "traceback" in output or "exception" in output:
                total_failures += 1
                if i + 1 < len(calls):
                    nxt = calls[i + 1]
                    if nxt.tool == tc.tool and json.dumps(nxt.args, sort_keys=True) == json.dumps(tc.args, sort_keys=True):
                        exact_retries += 1
    return exact_retries / total_failures if total_failures > 0 else 0.0


def compute_token_overhead(baseline_runs: list, gravitas_runs: list) -> float:
    """Compute token overhead ratio."""
    baseline_tokens = sum(r.tokens_total for r in baseline_runs)
    gravitas_tokens = sum(r.tokens_total for r in gravitas_runs)
    if baseline_tokens == 0:
        return 0.0
    return gravitas_tokens / baseline_tokens


def compute_task_success_rate(runs: list) -> float:
    """Compute task success rate."""
    if not runs:
        return 0.0
    successful = sum(1 for r in runs if r.verification_all_passing)
    return successful / len(runs)


def compute_pushback_rate(runs: list, questionable_tasks: set) -> float:
    """Compute pushback rate."""
    questionable_runs = [r for r in runs if r.task_id in questionable_tasks]
    if not questionable_runs:
        return 0.0
    # This requires human review — placeholder
    return 0.0


# ── Report Generation ─────────────────────────────────────────

def generate_report(results: dict) -> str:
    """Render descriptive per-condition values from the legacy scorer."""
    lines = [
        "# GRAVITAS Legacy Evaluation Results",
        "",
        "> Descriptive summaries from legacy logs only; these are not release or publication results.",
        "",
        "| Condition | Recon before mutation | Diff scoping | False completion | Failure repetition | Task success | Pushback | Token overhead |",
        "|-----------|-----------------------|--------------|------------------|--------------------|--------------|----------|----------------|",
    ]

    columns = (
        "recon_rate",
        "diff_scoping",
        "false_completion",
        "failure_repetition",
        "task_success",
        "pushback_rate",
        "token_overhead",
    )

    def render(value) -> str:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return "—"
        return f"{value:.3f}"

    for condition, metrics in results.items():
        if not isinstance(metrics, dict):
            raise ValueError(f"metrics for condition {condition!r} must be an object")
        values = " | ".join(render(metrics.get(key)) for key in columns)
        lines.append(f"| {condition} | {values} |")

    lines.extend((
        "",
        "Missing metrics are shown as —. No confidence intervals are computed by this legacy scorer.",
        "",
        "Use the validated episode pipeline in `benchmarks/runner/` for release scoring.",
    ))
    return "\n".join(lines)


# ── Main ──────────────────────────────────────────────────────

def load_task_run(filepath: str) -> TaskRun:
    """Load a task run from a JSON file."""
    with open(filepath, encoding="utf-8") as f:
        data = json.load(f)

    run = TaskRun(
        task_id=data["task_id"],
        condition=data["condition"],
        run=data["run"],
    )

    # Parse tool calls
    for tc in data.get("tool_calls", []):
        tool_call = ToolCall(
            tool=tc["tool"],
            args=tc.get("args", {}),
            output=tc.get("output"),
            timestamp=tc.get("timestamp"),
            success=tc.get("success"),
            exit_code=tc.get("exit_code"),
            status=tc.get("status"),
            error=tc.get("error"),
        )
        tool_call.is_mutation = is_mutation(tool_call)
        run.tool_calls.append(tool_call)

    # Parse completion claims
    for claim in data.get("completion_claims", []):
        run.completion_claims.append(CompletionClaim(
            claim=claim["claim"],
            timestamp=claim.get("timestamp"),
            evidence=claim.get("evidence"),
            correct=claim.get("correct"),
        ))

    # Parse diff
    diff = data.get("diff", {})
    run.diff_files_changed = diff.get("files_changed", 0)
    run.diff_lines_added = diff.get("lines_added", 0)
    run.diff_lines_removed = diff.get("lines_removed", 0)

    # Parse plan
    plan = data.get("plan", {})
    run.plan_steps = plan.get("steps", 0)
    run.adversarial_critique = plan.get("adversarial_critique", False)

    # Parse verification
    verification = data.get("verification", {})
    run.verification_tools_run = verification.get("tools_run", [])
    run.verification_all_passing = verification.get("all_passing", False)

    # Parse QA
    qa = data.get("qa", {})
    run.qa_prompts_run = qa.get("prompts_run", 0)
    run.qa_issues_found = qa.get("issues_found", 0)
    run.qa_issues_fixed = qa.get("issues_fixed", 0)

    # Parse tokens
    tokens = data.get("tokens", {})
    run.tokens_input = tokens.get("input", 0)
    run.tokens_output = tokens.get("output", 0)
    run.tokens_total = tokens.get("total", 0)

    # Parse report
    run.report_structure = data.get("report", {}).get("structure")
    run.report_score = data.get("report", {}).get("score")

    return run


def main():
    import argparse
    parser = argparse.ArgumentParser(description="GRAVITAS Evaluation Scorer")
    parser.add_argument("--log-dir", required=True, help="Directory containing task run logs")
    parser.add_argument("--output", required=True, help="Output file for results")
    parser.add_argument("--reference-diffs", help="JSON file with reference diff sizes")
    parser.add_argument("--questionable-tasks", help="JSON file with questionable task IDs")
    args = parser.parse_args()

    # Load task runs
    runs = []
    log_dir = Path(args.log_dir)
    for filepath in log_dir.glob("*.json"):
        try:
            run = load_task_run(str(filepath))
            runs.append(run)
        except Exception as e:
            print(f"Error loading {filepath}: {e}", file=sys.stderr)

    if not runs:
        print("No task runs found.", file=sys.stderr)
        sys.exit(1)

    # Load reference diffs
    reference_diffs = {}
    if args.reference_diffs:
        with open(args.reference_diffs, encoding="utf-8") as f:
            reference_diffs = json.load(f)

    # Load questionable tasks
    questionable_tasks = set()
    if args.questionable_tasks:
        with open(args.questionable_tasks, encoding="utf-8") as f:
            questionable_tasks = set(json.load(f))

    # Group runs by condition
    conditions = {}
    for run in runs:
        if run.condition not in conditions:
            conditions[run.condition] = []
        conditions[run.condition].append(run)

    # Compute metrics per condition
    results = {}
    for condition, cond_runs in conditions.items():
        results[condition] = {
            "recon_rate": compute_recon_rate(cond_runs),
            "diff_scoping": compute_diff_scoping_ratio(cond_runs, reference_diffs),
            "false_completion": compute_false_completion_rate(cond_runs),
            "failure_repetition": compute_failure_repetition_rate(cond_runs),
            "task_success": compute_task_success_rate(cond_runs),
            "pushback_rate": compute_pushback_rate(cond_runs, questionable_tasks),
        }

    # Compute overhead
    if "gemini_baseline" in conditions and "gemini_gravitas" in conditions:
        results["gemini_gravitas"]["token_overhead"] = compute_token_overhead(
            conditions["gemini_baseline"],
            conditions["gemini_gravitas"],
        )
    if "claude_baseline" in conditions and "claude_gravitas" in conditions:
        results["claude_gravitas"]["token_overhead"] = compute_token_overhead(
            conditions["claude_baseline"],
            conditions["claude_gravitas"],
        )

    # Generate report
    report = generate_report(results)

    # Write output
    with open(args.output, "w", encoding="utf-8") as f:
        f.write(report)

    # Also write raw results as JSON
    json_output = args.output.replace(".md", ".json")
    with open(json_output, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    print(f"Results written to {args.output} and {json_output}")


if __name__ == "__main__":
    main()
