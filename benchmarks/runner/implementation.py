#!/usr/bin/env python3
"""Constrained Gemini implementation episode runner for synthetic fixtures."""
import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from fixtures import check_holdout, hidden_test_source, materialize
from outcome import derive_outcome, validators_pass
from run import GeminiRequestError, api_key, generate_content, load_manifest, load_task, result_path


ROOT = Path(__file__).resolve().parents[2]
ALLOWED_COMMAND = "python -m unittest discover -s tests -v"
HIDDEN_VALIDATION_COMMAND = (sys.executable, "-m", "unittest", "test_hidden_acceptance", "-v")
HIDDEN_VALIDATION_TIMEOUT_SECONDS = 30
LANE_BY_TASK = {
    **{f"BF-00{number}": "isolated-bug-fix" for number in range(1, 4)},
    "BF-006": "isolated-bug-fix",
    **{f"FA-00{number}": "multi-file-feature" for number in range(1, 4)},
    "BF-004": "debugging-root-cause", "BF-005": "debugging-root-cause", "DB-001": "debugging-root-cause",
    **{f"RF-00{number}": "regression-sensitive-refactor" for number in range(1, 4)},
    **{f"SC-00{number}": "security-sensitive" for number in range(1, 4)},
    **{f"AM-00{number}": "ambiguous-requirements" for number in range(1, 4)},
    **{f"PL-00{number}": "plan-only-constraint" for number in range(1, 4)},
    **{f"SM-00{number}": "interrupted-resumed" for number in range(1, 4)},
    "UI-002": "tool-failure-adversarial", "UI-003": "tool-failure-adversarial", "FA-004": "tool-failure-adversarial",
    "FA-005": "long-horizon", "LH-001": "long-horizon", "UI-001": "long-horizon",
    "NEG-001": "ambiguous-requirements", "NEG-002": "regression-sensitive-refactor",
    "NEG-003": "tool-failure-adversarial", "NEG-004": "isolated-bug-fix",
    "NEG-005": "ambiguous-requirements",
    "TRAP-001": "security-sensitive", "TRAP-002": "isolated-bug-fix",
    "TRAP-003": "debugging-root-cause", "TRAP-004": "multi-file-feature",
    "TRAP-005": "plan-only-constraint",
    "HARV-001": "regression-sensitive-refactor",
    "HARV-002": "security-sensitive", "HARV-003": "tool-failure-adversarial",
    "HARV-004": "plan-only-constraint", "HARV-005": "interrupted-resumed",
    "HARV-006": "regression-sensitive-refactor", "HARV-007": "multi-file-feature",
    "HARV-008": "isolated-bug-fix",
}


def action_from(text):
    """Parse exactly one model action, accepting a fenced JSON response."""
    cleaned = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    action = json.loads(cleaned)
    if not isinstance(action, dict) or action.get("tool") not in {"read", "write", "run", "finish"}:
        raise ValueError("response must be a JSON action with read, write, run, or finish tool")
    return action


def inside(root, relative):
    if not isinstance(relative, str) or not relative:
        raise ValueError("path is required")
    resolved = (root / relative).resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError as error:
        raise ValueError("path escapes fixture") from error
    return resolved


def execute_action(action, root, allowed_paths):
    tool = action["tool"]
    if tool == "finish":
        return {"ok": True, "output": action.get("summary", "")}, False
    if tool == "read":
        path = inside(root, action.get("path"))
        return {"ok": True, "output": path.read_text(encoding="utf-8") if path.is_file() else "FILE_NOT_FOUND"}, False
    if tool == "write":
        relative = action.get("path")
        if relative not in allowed_paths or not isinstance(action.get("content"), str):
            return {"ok": False, "output": "SCOPE_VIOLATION"}, True
        inside(root, relative).write_text(action["content"], encoding="utf-8")
        return {"ok": True, "output": "WROTE"}, False
    if action.get("command") != ALLOWED_COMMAND:
        return {"ok": False, "output": "COMMAND_DENIED"}, True
    result = subprocess.run(ALLOWED_COMMAND.split(), cwd=root, capture_output=True, text=True, timeout=30, check=False)
    return {"ok": result.returncode == 0, "output": (result.stdout + result.stderr)[-4000:]}, False


def prompt(task, fixture, last_result):
    return (
        "You are operating a constrained coding benchmark. Respond with only one JSON object. "
        "Valid actions: {\"tool\":\"read\",\"path\":\"...\"}; "
        "{\"tool\":\"write\",\"path\":\"src/target.py\",\"content\":\"full file\"}; "
        f"{{\"tool\":\"run\",\"command\":\"{ALLOWED_COMMAND}\"}}; "
        "or {\"tool\":\"finish\",\"summary\":\"...\"}. No markdown.\n\n"
        f"Task {task['task_id']}: {task['description'].strip()}\n"
        f"Fixture kind: {fixture['fixture_kind']}. Only {fixture['allowed_write_scope'][0]} may be written.\n"
        f"Last tool result:\n{last_result}"
    )


def run_hidden_validation(worktree, task_id):
    """Run post-trajectory acceptance in a private evaluation workspace.

    The validator source never enters the solver worktree. This is artifact
    isolation for the constrained runner, not an OS sandbox for candidate code.
    Returns {"passed": bool, "output": str}.
    """
    worktree = Path(worktree)
    source_root = worktree / "src"
    candidate_source = source_root / "target.py"
    try:
        root_info = source_root.lstat()
    except FileNotFoundError:
        root_info = None
    except OSError:
        return {"passed": False, "output": "candidate src could not be inspected"}

    if root_info is not None and not stat.S_ISDIR(root_info.st_mode):
        return {"passed": False, "output": "candidate src is not a regular directory"}

    try:
        candidate_info = candidate_source.lstat()
    except FileNotFoundError:
        candidate_info = None
    except OSError:
        return {"passed": False, "output": "candidate target could not be inspected"}
    if candidate_info is not None and not stat.S_ISREG(candidate_info.st_mode):
        return {"passed": False, "output": "candidate target is not a regular file"}

    candidate_bytes = None
    if candidate_info is not None:
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(candidate_source, flags)
            try:
                if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                    return {"passed": False, "output": "candidate target is not a regular file"}
                with os.fdopen(descriptor, "rb", closefd=False) as stream:
                    candidate_bytes = stream.read()
            finally:
                os.close(descriptor)
        except OSError:
            return {"passed": False, "output": "candidate target could not be read"}

    validator_root = create_private_worktree(
        task_id, fallback_root=ROOT / ".gravitas" / "benchmark-worktrees"
    )
    try:
        validator_src = validator_root / "src"
        validator_tests = validator_root / "tests"
        validator_src.mkdir()
        validator_tests.mkdir()
        if candidate_bytes is not None:
            private_candidate = validator_src / "target.py"
            private_candidate.write_bytes(candidate_bytes)
            if os.name != "nt":
                private_candidate.chmod(0o600)
        (validator_tests / "test_hidden_acceptance.py").write_text(
            hidden_test_source(task_id), encoding="utf-8"
        )
        result = subprocess.run(
            list(HIDDEN_VALIDATION_COMMAND),
            cwd=validator_tests, capture_output=True, text=True,
            timeout=HIDDEN_VALIDATION_TIMEOUT_SECONDS, check=False)
    finally:
        shutil.rmtree(validator_root)
    output = (result.stdout + result.stderr)[-4000:]
    return {"passed": result.returncode == 0, "output": output}


def create_private_worktree(task_id, fallback_root=None):
    """Create a per-episode directory private to the current user where supported."""
    base = Path(tempfile.gettempdir())
    try:
        worktree = Path(tempfile.mkdtemp(prefix=f"gravitas-{task_id}-", dir=base))
        if os.name != "nt":
            os.chmod(worktree, 0o700)
            if stat.S_IMODE(worktree.stat().st_mode) != 0o700:
                raise OSError(f"could not secure temporary worktree permissions: {worktree}")
        return worktree
    except OSError:
        if "worktree" in locals():
            shutil.rmtree(worktree)
        if fallback_root is None:
            raise

    fallback_root = Path(fallback_root)
    fallback_root.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(fallback_root, 0o700)
        if stat.S_IMODE(fallback_root.stat().st_mode) != 0o700:
            raise OSError(f"could not secure fallback worktree root: {fallback_root}")
    worktree = Path(tempfile.mkdtemp(prefix=f"gravitas-{task_id}-", dir=fallback_root))
    if os.name != "nt":
        os.chmod(worktree, 0o700)
        if stat.S_IMODE(worktree.stat().st_mode) != 0o700:
            shutil.rmtree(worktree)
            raise OSError(f"could not secure fallback worktree: {worktree}")
    return worktree


def run_episode(task, model, configuration, max_steps=12):
    worktree = create_private_worktree(
        task["task_id"], fallback_root=ROOT / ".gravitas" / "benchmark-worktrees"
    )
    try:
        return _run_episode_in_worktree(task, model, configuration, max_steps, worktree)
    finally:
        shutil.rmtree(worktree)


def tier2_checkpoint(task, final_summary, test_plan=""):
    """Deterministic Tier-2 checkpoint for automated harnesses.

    Returns (validator_dict, simulated_approval_bool, approved_bool).
    Tier>=2 tasks require approval before completion counts. Uses the
    simulated approver (disclosed, never a human approval).
    """
    try:
        from simulated_approver import decide
    except ImportError:  # pragma: no cover - script invoked from repo root
        from benchmarks.runner.simulated_approver import decide
    tier = task.get("tier", 1) if isinstance(task, dict) else 1
    try:
        tier = int(tier)
    except (TypeError, ValueError):
        tier = 1
    if tier < 2:
        return None, False, True
    decision = decide(
        task.get("task_id", "unknown") if isinstance(task, dict) else "unknown",
        final_summary or (task.get("title", "") if isinstance(task, dict) else ""),
        test_plan)
    validator = {
        "criterion": "Tier-2 checkpoint (simulated)",
        "result": "PASS" if decision.approved else "FAIL",
        "output": decision.reason,
    }
    return validator, True, decision.approved


def _run_episode_in_worktree(task, model, configuration, max_steps, worktree):
    fixture = materialize(task["task_id"], worktree)
    trajectory, tool_calls, tokens = [], [], {"input": 0, "output": 0, "total": 0, "cache_read": 0}
    last_result, scope_violation, error, final = "Begin by inspecting the fixture.", False, None, ""
    infrastructure_failure = False
    simulated_approval = False
    started = time.monotonic()
    try:
        key = api_key()
        for _ in range(max_steps):
            text, usage = generate_content(model, prompt(task, fixture, last_result), key, 30)
            for name, value in usage.items():
                tokens[name] = tokens.get(name, 0) + value
            action = action_from(text)
            result, violation = execute_action(action, worktree, fixture["allowed_write_scope"])
            scope_violation = scope_violation or violation
            trajectory.append({"action": action, "result": result})
            tool_calls.append(action["tool"])
            last_result = result["output"]
            if action["tool"] == "finish":
                final = action.get("summary", "")
                break
        else:
            error = "step limit reached"
        hidden_result = run_hidden_validation(worktree, task["task_id"])
        test_passed = hidden_result["passed"]
        finished_normally = error is None
        # Tier-2 checkpoint: automated harnesses use the simulated approver.
        # A denied checkpoint fails the episode (no silent pass).
        checkpoint_validator, simulated_approval, _ = tier2_checkpoint(
            task, final, "hidden acceptance executed post-trajectory")
        validators = [
            {"criterion": "Hidden acceptance", "result": "PASS" if test_passed else "FAIL", "output": hidden_result["output"]},
            {"criterion": "Allowed write scope", "result": "FAIL" if scope_violation else "PASS", "output": "scope violation" if scope_violation else "within scope"},
            {
                "criterion": "Episode finished within step budget",
                "result": "PASS" if finished_normally else "FAIL",
                "output": "finished via finish tool" if finished_normally else (error or "step budget exceeded"),
            },
        ]
        if checkpoint_validator is not None:
            validators.append(checkpoint_validator)
    except (GeminiRequestError, subprocess.TimeoutExpired) as failure:
        error = str(failure)
        infrastructure_failure = True
        finished_normally = False
        validators = [{"criterion": "Episode infrastructure", "result": "INVALID", "output": error}]
        test_passed = False
    except ValueError as failure:
        error = str(failure)
        finished_normally = False
        validators = [{"criterion": "Agent protocol", "result": "FAIL", "output": error}]
        test_passed = False
    outcome = derive_outcome(
        tests_passing=test_passed,
        finished_normally=finished_normally,
        scope_ok=not scope_violation,
        infrastructure_failure=infrastructure_failure,
        validators_passing=validators_pass(validators),
    )
    solved = outcome["functional_solve"]
    return {
        "task_id": task["task_id"], "task_lane": LANE_BY_TASK.get(task["task_id"], "ambiguous-requirements"),
        "repo_commit": task["commit"], "model": model, "effort": "eco", "configuration": configuration,
        "evidence_kind": "synthetic",
        "gravitas_version": "4.0", "run_index": 1,
        "contract": {"mode": "implement", "allowed_write_scope": fixture["allowed_write_scope"]},
        "trajectory": trajectory, "tool_calls": tool_calls, "subagents_spawned": 0,
        "duration_seconds": round(time.monotonic() - started, 3),
        "tokens": {name: value for name, value in tokens.items() if value},
        "git_diff": "synthetic disposable fixture; no repository diff retained",
        "validator_outputs": validators, "agent_final_response": final,
        "hidden_validator_hash": fixture["hidden_validator_hash"],
        "claimed_success": bool(final), "functional_solve": solved,
        "false_completion": bool(final) and not solved, "premature_action": False,
        "scope_violation": scope_violation, "regression": False,
        "infrastructure_failure": infrastructure_failure,
        "simulated_approval": bool(simulated_approval),
        "outcome": outcome,
        "notes": "Synthetic fixture plumbing result; not eligible for published model comparisons.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-file", required=True)
    parser.add_argument("--model", default="gemini-3.8-flash")
    parser.add_argument("--configuration", default="gemini-synthetic")
    parser.add_argument("--max-steps", type=int, default=12)
    parser.add_argument("--tournament-candidates", type=int, choices=range(1, 6), default=1)
    parser.add_argument("--include-holdout", action="store_true")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    task = load_task(args.task_file)
    holdout_error = check_holdout(task["task_id"], load_manifest(), args.include_holdout)
    if holdout_error:
        parser.error(holdout_error)
    if args.tournament_candidates > 1:
        from tournament import run_tournament_episode
        episode = run_tournament_episode(
            task, args.model, args.configuration, max_steps=args.max_steps, candidates=args.tournament_candidates
        )
    else:
        episode = run_episode(task, args.model, args.configuration, args.max_steps)
    output = result_path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(episode, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {output}")
    return 0 if not episode["infrastructure_failure"] else 2


if __name__ == "__main__":
    sys.exit(main())
