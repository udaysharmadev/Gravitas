#!/usr/bin/env python3
"""Prepare and evaluate one local, pinned repository task without inference.

This draft tool does not sandbox candidate code or establish secret holdout
custody. Run it only with a trusted candidate and a separately restricted
solver environment. It never emits benchmark episodes or model results.
"""
import argparse
import ast
import hashlib
import importlib.metadata
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parents[2]
CASE = ROOT / "benchmarks/repository_tasks/evidence_freshness"
CANARY_PATTERN = re.compile(
    r"^gravitas-bench-canary-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$"
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def metadata():
    task = json.loads((CASE / "task.json").read_text(encoding="utf-8"))
    validator_path = CASE / "validator.py"
    validator_bytes = validator_path.read_bytes()
    if digest(validator_bytes) != task["validator_sha256"]:
        raise ValueError("evaluator validator digest does not match task metadata")
    validator_source = validator_bytes.decode("utf-8")
    canary = task.get("canary")
    if not isinstance(canary, str) or not CANARY_PATTERN.fullmatch(canary):
        raise ValueError("task canary must use gravitas-bench-canary-<lowercase-uuid>")
    if f"# {canary}" not in validator_source:
        raise ValueError("task canary is missing from the evaluator source")
    if (task.get("evidence_kind") != "offline_repository_fixture"
            or task.get("holdout") is not False
            or task.get("release_eligible") is not False):
        raise ValueError("public fixture must be marked non-holdout and release-ineligible")

    criteria = task.get("acceptance_criteria")
    if not isinstance(criteria, list) or not criteria or any(not isinstance(item, dict) for item in criteria):
        raise ValueError("task acceptance criteria must be a non-empty list of objects")
    criterion_ids = [item.get("id") for item in criteria]
    statements = [item.get("statement") for item in criteria]
    validator_tests = [item.get("validator_test") for item in criteria]
    if (any(not isinstance(value, str) or not value.strip() for value in criterion_ids)
            or len(criterion_ids) != len(set(criterion_ids))
            or any(not isinstance(value, str) or not value.strip() for value in statements)
            or any(not isinstance(value, str) or not value.startswith("test_") for value in validator_tests)
            or len(validator_tests) != len(set(validator_tests))):
        raise ValueError("task criteria and validator test names must be non-empty and unique")
    tree = ast.parse(validator_source, filename=str(validator_path))
    acceptance_classes = [node for node in tree.body
                          if isinstance(node, ast.ClassDef) and node.name == "FreshnessAcceptance"]
    if len(acceptance_classes) != 1:
        raise ValueError("evaluator must define exactly one FreshnessAcceptance test class")
    actual_tests = {node.name for node in acceptance_classes[0].body
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name.startswith("test_")}
    if set(validator_tests) != actual_tests:
        raise ValueError("task criteria must map one-to-one to evaluator acceptance tests")
    return task


def archive(repo, commit):
    result = subprocess.run(["git", "-c", "core.autocrlf=false", "archive", "--format=tar", commit],
                            cwd=repo, capture_output=True, check=False)
    if result.returncode:
        raise ValueError("pinned commit is not available in the local Git repository")
    return result.stdout


def unpack(data, destination):
    """Extract only regular files and directories; reject links and traversal."""
    destination.mkdir(parents=True, exist_ok=False)
    try:
        seen = set()
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as bundle:
            for member in bundle:
                name = PurePosixPath(member.name)
                if name.is_absolute() or not name.parts or ".." in name.parts or "\\" in member.name:
                    raise ValueError("unsafe archive path")
                if name in seen:
                    raise ValueError("duplicate archive path")
                seen.add(name)
                target = destination.joinpath(*name.parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.extractfile(member) as source, target.open("xb") as output:
                        shutil.copyfileobj(source, output)
                    target.chmod(member.mode & 0o777)
                else:
                    raise ValueError("archive contains a link or special file")
    except Exception:
        shutil.rmtree(destination)
        raise


def files(root):
    found = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("candidate workspace contains a symlink")
        if path.is_file():
            relative = path.relative_to(root).as_posix()
            found[relative] = (digest(path.read_bytes()), stat.S_IMODE(path.stat().st_mode))
        elif path.is_dir():
            found[path.relative_to(root).as_posix()] = ("directory", stat.S_IMODE(path.stat().st_mode))
        else:
            raise ValueError("candidate workspace contains a special file")
    return found


def prepare(repo, workspace):
    task = metadata()
    data = archive(repo, task["base_commit"])
    unpack(data, workspace)
    try:
        if digest((workspace / "LICENSE").read_bytes()) != task["license_sha256"]:
            raise ValueError("pinned license does not match the task")
        if digest((workspace / task["target"]).read_bytes()) != task["target_base_sha256"]:
            raise ValueError("pinned target does not match the task")
    except Exception:
        shutil.rmtree(workspace)
        raise
    return {"task_id": task["task_id"], "dataset_version": task["dataset_version"],
            "repository_url": task["repository_url"], "license": task["license"],
            "base_commit": task["base_commit"], "license_sha256": task["license_sha256"],
            "target_base_sha256": task["target_base_sha256"], "archive_sha256": digest(data),
            "validator_sha256": task["validator_sha256"],
            "requirements_sha256": digest((CASE / "requirements.txt").read_bytes()),
            "evidence_kind": task["evidence_kind"], "holdout": task["holdout"],
            "release_eligible": task["release_eligible"], "model_trajectory": None}


def execute(command, cwd):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.pop("PYTHONPATH", None)
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True,
                            text=True, timeout=120, check=False)
    output = result.stdout + result.stderr
    for path, label in ((cwd, "<workspace>"), (CASE, "<evaluator>"), (ROOT, "<repository>")):
        output = output.replace(str(path), label).replace(path.as_posix(), label)
    output = re.sub(r"(Ran \d+ tests? in )\d+(?:\.\d+)?s", r"\1<elapsed>s", output)
    return {"passed": result.returncode == 0, "exit_code": result.returncode,
            "output": output[-6000:]}


def regression_comparison(baseline, candidate):
    """Compare whole-suite outcomes; two failures need per-test investigation."""
    outcomes = {(True, True): "both_passed", (True, False): "candidate_only_failed",
                (False, True): "baseline_only_failed", (False, False): "both_failed_unattributed"}
    return outcomes[baseline["passed"], candidate["passed"]]


def evaluate(repo, workspace):
    task = metadata()
    try:
        jsonschema_version = importlib.metadata.version("jsonschema")
    except importlib.metadata.PackageNotFoundError as error:
        raise ValueError("jsonschema is required for the historical regression suite") from error
    dependencies = {}
    pinned = True
    for line in (CASE / "requirements.txt").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        name, expected_version = line.split("==", 1)
        try:
            version = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            version = None
        dependencies[name] = version
        pinned = pinned and version == expected_version
    if not workspace.is_dir() or workspace.is_symlink():
        raise ValueError("candidate workspace must be an existing directory")
    with tempfile.TemporaryDirectory(prefix="gravitas-repo-baseline-") as temp:
        baseline = Path(temp) / "baseline"
        provenance = prepare(repo, baseline)
        expected, actual = files(baseline), files(workspace)
        changed = sorted(name for name in set(expected) | set(actual)
                         if expected.get(name) != actual.get(name))
        out_of_scope = [name for name in changed if name != task["target"]]
        if out_of_scope:
            raise ValueError("candidate changed files outside scope: " + ", ".join(out_of_scope[:5]))
        if task["target"] not in actual:
            raise ValueError("candidate removed the target file")

        def run_checks(tree):
            acceptance = execute([sys.executable, "-I", str(CASE / "validator.py"), str(tree.resolve())], tree)
            regression = execute([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests",
                                  "-p", "test_verification.py"], tree)
            return acceptance, regression

        baseline_acceptance, baseline_regression = run_checks(baseline)
        if files(baseline) != expected:
            raise ValueError("validator or regression tests changed the baseline workspace")
        baseline_output = baseline_acceptance["output"]
        if (baseline_acceptance["exit_code"] != 1 or "Ran 3 tests" not in baseline_output
                or "FAIL: test_unknown_write_times_never_prove_freshness" not in baseline_output
                or "FAILED (failures=" not in baseline_output or "errors=" in baseline_output):
            raise ValueError("baseline acceptance did not reproduce the expected test failure")
        acceptance, regression = run_checks(workspace)
        # Detect test side effects instead of crediting changed artifacts.
        if files(workspace) != actual:
            raise ValueError("validator or regression tests changed the candidate workspace")
    return {**provenance, "changed_files": changed, "acceptance": acceptance,
            "regression": regression, "passed": acceptance["passed"] and regression["passed"],
            "baseline": {"acceptance": baseline_acceptance, "regression": baseline_regression},
            "regression_comparison": regression_comparison(baseline_regression, regression),
            "regression_suite_sha256": expected["tests/test_verification.py"][0],
            "runner_sha256": digest(Path(__file__).read_bytes()),
            "candidate_target_sha256": actual[task["target"]][0],
            "python_version": sys.version.split()[0],
            "jsonschema_version": jsonschema_version,
            "dependencies": dependencies,
            "environment_matches_documented": pinned and sys.version.split()[0] == "3.14.6",
            "evidence_kind": "offline_repository_fixture", "model_comparison": False}


def reproduce(repo, output):
    """Save an offline report showing the pinned buggy baseline still fails acceptance."""
    with tempfile.TemporaryDirectory(prefix="gravitas-repo-reproduction-") as temporary:
        workspace = Path(temporary) / "candidate"
        prepare(repo, workspace)
        report = evaluate(repo, workspace)
    reproduced = (not report["acceptance"]["passed"]
                  and report["regression"]["passed"]
                  and not report["baseline"]["acceptance"]["passed"]
                  and report["baseline"]["regression"]["passed"]
                  and report["regression_comparison"] == "both_passed")
    if not reproduced:
        raise ValueError("pinned baseline did not reproduce the expected acceptance failure")
    report.update({
        "artifact_type": "offline_reproduction_report",
        "evidence_kind": "offline_repository_fixture_reproduction",
        "reproduced_baseline_failure": True,
        "model_trajectory": None,
        "holdout": False,
        "release_eligible": False,
        "model_comparison": False,
        "output_normalization": [
            "local workspace, evaluator, and repository paths replaced with placeholders",
            "unittest elapsed time replaced with <elapsed>",
        ],
    })
    output = output.absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(report, indent=2) + "\n"
    output.write_text(encoded, encoding="utf-8")
    return {"status": "REPRODUCED", "artifact": output.name,
            "sha256": digest(encoded.encode("utf-8")), "bytes": len(encoded.encode("utf-8"))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "evaluate", "reproduce"))
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        if args.operation == "reproduce":
            if args.output is None:
                parser.error("reproduce requires --output")
            result = reproduce(args.repo.resolve(), args.output)
        else:
            if args.workspace is None:
                parser.error(f"{args.operation} requires --workspace")
            result = (prepare(args.repo.resolve(), args.workspace.absolute()) if args.operation == "prepare"
                      else evaluate(args.repo.resolve(), args.workspace.absolute()))
    except (OSError, ValueError, subprocess.TimeoutExpired, tarfile.TarError) as error:
        print(json.dumps({"status": "INVALID", "error": str(error)}))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if args.operation in ("prepare", "reproduce") or result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
