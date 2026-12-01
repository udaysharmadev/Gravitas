#!/usr/bin/env python3
"""Prepare and evaluate one local, pinned repository task without inference.

This draft tool does not sandbox candidate code or establish secret holdout
custody. Run it only with a trusted candidate and a separately restricted
solver environment. It never emits benchmark episodes or model results.
"""
import argparse
import hashlib
import importlib.metadata
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parents[2]
CASE = ROOT / "benchmarks/repository_tasks/evidence_freshness"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def metadata():
    task = json.loads((CASE / "task.json").read_text(encoding="utf-8"))
    if digest((CASE / "validator.py").read_bytes()) != task["validator_sha256"]:
        raise ValueError("evaluator validator digest does not match task metadata")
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
            "requirements_sha256": digest((CASE / "requirements.txt").read_bytes())}


def execute(command, cwd):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.pop("PYTHONPATH", None)
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True,
                            text=True, timeout=120, check=False)
    return {"passed": result.returncode == 0, "exit_code": result.returncode,
            "output": (result.stdout + result.stderr)[-6000:]}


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "evaluate"))
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--workspace", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = (prepare(args.repo.resolve(), args.workspace.absolute()) if args.operation == "prepare"
                  else evaluate(args.repo.resolve(), args.workspace.absolute()))
    except (OSError, ValueError, subprocess.TimeoutExpired, tarfile.TarError) as error:
        print(json.dumps({"status": "INVALID", "error": str(error)}))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if args.operation == "prepare" or result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
