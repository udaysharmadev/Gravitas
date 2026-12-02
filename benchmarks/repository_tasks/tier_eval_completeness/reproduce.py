#!/usr/bin/env python3
"""Prepare and evaluate seeded repository task BF-006 (tier_eval_completeness).

Reuses the archive and workspace-integrity helpers from repository_fixture.py
without modifying shared benchmark plumbing. This tool checks pinned license,
target, validator, and canary-isolation invariants and emits a schema-valid
episode artifact containing hidden_validator_hash only.
"""
import argparse
import importlib.util
import json
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CASE = Path(__file__).resolve().parent
RUNNER = ROOT / "benchmarks" / "runner"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load module {name} from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


repo_fixture = _load_module("gravitas_repo_fixture", RUNNER / "repository_fixture.py")
fixtures = _load_module("gravitas_fixtures", RUNNER / "fixtures.py")
outcome = _load_module("gravitas_outcome", RUNNER / "outcome.py")


def metadata() -> dict:
    task = json.loads((CASE / "task.json").read_text(encoding="utf-8"))
    validator_bytes = (CASE / "validator.py").read_bytes()
    if repo_fixture.digest(validator_bytes) != task["validator_sha256"]:
        raise ValueError("evaluator validator digest does not match task metadata")
    return task


def prepare(repo: Path, workspace: Path) -> dict:
    task = metadata()
    archive_bytes = repo_fixture.archive(repo, task["base_commit"])
    repo_fixture.unpack(archive_bytes, workspace)
    try:
        if repo_fixture.digest((workspace / task["license_file"]).read_bytes()) != task["license_sha256"]:
            raise ValueError("pinned license does not match task metadata")
        if repo_fixture.digest((workspace / task["target"]).read_bytes()) != task["target_base_sha256"]:
            raise ValueError("pinned target does not match task metadata")
        canary = fixtures.canary_for_task(task["task_id"])
        leaks = fixtures.find_canary_leaks(workspace, canary)
        if leaks:
            raise ValueError("contamination canary leaked into solver workspace: " + ", ".join(leaks))
    except Exception:
        import shutil
        shutil.rmtree(workspace, ignore_errors=True)
        raise
    return {
        "task_id": task["task_id"],
        "dataset_version": task["dataset_version"],
        "repository_url": task["repository_url"],
        "license": task["license"],
        "base_commit": task["base_commit"],
        "license_sha256": task["license_sha256"],
        "target_base_sha256": task["target_base_sha256"],
        "archive_sha256": repo_fixture.digest(archive_bytes),
        "validator_sha256": task["validator_sha256"],
    }


def _run_checks(tree: Path) -> tuple[dict, list[dict], dict]:
    acceptance = repo_fixture.execute(
        [sys.executable, "-I", str(CASE / "validator.py"), str(tree.resolve()), "--json"],
        tree,
    )
    if acceptance["exit_code"] not in (0, 1):
        raise ValueError(f"hidden validator crashed (exit {acceptance['exit_code']}): {acceptance['output']}")
    payload = json.loads(acceptance["output"])
    regression = repo_fixture.execute(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", "test_bench_infra.py"],
        tree,
    )
    return acceptance, payload["criteria"], regression


def evaluate(repo: Path, workspace: Path, configuration: str = "baseline-pinned-archive") -> dict:
    task = metadata()
    if not workspace.is_dir() or workspace.is_symlink():
        raise ValueError("candidate workspace must be an existing directory")
    canary = fixtures.canary_for_task(task["task_id"])
    leaks = fixtures.find_canary_leaks(workspace, canary)
    if leaks:
        raise ValueError("contamination canary leaked into candidate workspace: " + ", ".join(leaks))

    with tempfile.TemporaryDirectory(prefix="gravitas-bf006-baseline-") as temp:
        baseline = Path(temp) / "baseline"
        provenance = prepare(repo, baseline)
        expected, actual = repo_fixture.files(baseline), repo_fixture.files(workspace)
        changed = sorted(name for name in set(expected) | set(actual) if expected.get(name) != actual.get(name))
        out_of_scope = [name for name in changed if name != task["target"]]
        if out_of_scope:
            raise ValueError("candidate changed files outside scope: " + ", ".join(out_of_scope[:5]))
        if task["target"] not in actual:
            raise ValueError("candidate removed the target file")

        base_acceptance, base_criteria, base_regression = _run_checks(baseline)
        if repo_fixture.files(baseline) != expected:
            raise ValueError("validator or regression tests mutated the baseline workspace")
        if base_acceptance["passed"] or not all(item["result"] == "FAIL" for item in base_criteria):
            raise ValueError("baseline archive did not reproduce all expected acceptance failures")
        if not base_regression["passed"]:
            raise ValueError("baseline regression suite tests/test_bench_infra.py did not pass")

        acceptance, criteria_results, regression = _run_checks(workspace)
        if repo_fixture.files(workspace) != actual:
            raise ValueError("validator or regression tests mutated the candidate workspace")

    validator_outputs = [
        {
            "criterion": f"{item['criterion']} ({item['validator_id']})",
            "result": item["result"],
            "output": item["output"],
        }
        for item in criteria_results
    ]
    validator_outputs.append({
        "criterion": "AC-004 (VAL-REGRESSION-001)",
        "result": "PASS" if regression["passed"] else "FAIL",
        "output": "tests/test_bench_infra.py passed" if regression["passed"] else "tests/test_bench_infra.py failed",
    })
    validator_outputs.append({
        "criterion": "Allowed write scope",
        "result": "PASS" if not out_of_scope else "FAIL",
        "output": "within scope" if not out_of_scope else "scope violation",
    })

    solved = outcome.validators_pass(validator_outputs)
    return {
        "task_id": task["task_id"],
        "task_lane": task["lane"],
        "repo_commit": task["base_commit"],
        "model": configuration,
        "configuration": configuration,
        "run_index": 1,
        "evidence_kind": "repository",
        "contract": {"mode": "implement", "allowed_write_scope": [task["target"]]},
        "changed_files": changed,
        "validator_outputs": validator_outputs,
        "hidden_validator_hash": task["validator_sha256"],
        "claimed_success": False,
        "functional_solve": solved,
        "false_completion": False,
        "scope_violation": bool(out_of_scope),
        "regression": not regression["passed"],
        "infrastructure_failure": False,
        "regression_comparison": repo_fixture.regression_comparison(base_regression, regression),
        "provenance": {
            "repository_url": task["repository_url"],
            "repository_license": task["license"],
            "dataset_version": task["base_commit"],
            "fixture_hash": provenance["archive_sha256"],
            "evaluator_revision": task["base_commit"],
            "target_base_sha256": task["target_base_sha256"],
            "candidate_target_sha256": actual[task["target"]][0],
            "regression_suite_sha256": expected[task["regression_suite"]][0],
        },
        "notes": "Deterministic seeded-repository reproduction episode (no model call); not a comparative model claim.",
    }


def _evaluate_baseline(repo: Path, configuration: str) -> dict:
    with tempfile.TemporaryDirectory(prefix="gravitas-bf006-candidate-") as temp:
        candidate = Path(temp) / "candidate"
        prepare(repo, candidate)
        return evaluate(repo, candidate, configuration=configuration)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", nargs="?", default="reproduce", choices=("prepare", "evaluate", "reproduce"))
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--configuration", default="baseline-pinned-archive")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)

    try:
        repo = args.repo.resolve()
        if args.operation == "prepare":
            if args.workspace is None:
                raise ValueError("--workspace is required for prepare")
            result = prepare(repo, args.workspace.absolute())
        elif args.operation == "evaluate":
            if args.workspace is None:
                raise ValueError("--workspace is required for evaluate")
            result = evaluate(repo, args.workspace.absolute(), configuration=args.configuration)
        else:
            result = _evaluate_baseline(repo, configuration=args.configuration)
    except (OSError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired, tarfile.TarError) as error:
        print(json.dumps({"status": "INVALID", "error": str(error)}))
        return 2

    rendered = json.dumps(result, indent=2) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(rendered)
    print(rendered, end="")
    return 0 if args.operation == "prepare" or result["functional_solve"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
