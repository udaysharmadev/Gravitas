#!/usr/bin/env python3
"""Validate GravitasBench schemas, provenance, and trigger-eval dataset."""
import argparse
from datetime import date
import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[2]
TASK_REGISTRY = ROOT / "benchmarks" / "tasks-registry.json"
HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
COMMIT_PATTERN = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
CANARY_PATTERN = re.compile(
    r"^gravitas-bench-canary-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$"
)


def _normalized_repository_url(value):
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    # Convert SCP-style SSH remotes (e.g. git@github.com:owner/repo.git)
    # without misinterpreting Windows drive paths (e.g. C:\path\repo.git).
    if "://" not in raw and ":" in raw:
        host_part, path_part = raw.split(":", 1)
        host_only = host_part.rsplit("@", 1)[-1]
        if len(host_only) > 1 and "/" not in host_part and "\\" not in host_part and path_part:
            raw = f"ssh://{host_part}/{path_part.lstrip('/')}"
    try:
        parsed = urlsplit(raw)
        port = parsed.port
        default_ports = {"https": 443, "http": 80, "ssh": 22}
        if port == default_ports.get(parsed.scheme.lower()):
            port = None
    except (TypeError, ValueError):
        return None
    if parsed.scheme not in ("https", "http", "ssh") or not parsed.hostname or parsed.query or parsed.fragment:
        return None
    path = parsed.path.rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    if not path:
        return None
    if not path.startswith("/"):
        path = f"/{path}"
    return (parsed.hostname.lower(), port, path.lower())


def _is_current_repository(repository_url):
    remotes = subprocess.run(
        ["git", "remote", "get-url", "origin"], cwd=ROOT,
        capture_output=True, text=True, check=False,
    )
    if remotes.returncode != 0:
        return False
    origin = _normalized_repository_url(remotes.stdout.strip())
    target = _normalized_repository_url(repository_url)
    return origin is not None and origin == target


def _github_repository(repository_url):
    parsed = urlsplit(repository_url)
    if parsed.hostname != "github.com":
        return None
    parts = parsed.path.strip("/").removesuffix(".git").split("/")
    return tuple(parts) if len(parts) == 2 and all(parts) else None


def _fetch_url(url):
    request = Request(url, headers={"User-Agent": "GravitasBench-Provenance-Audit"})
    with urlopen(request, timeout=30) as response:
        return response.read()


def check_source_pin(repository_url, commit, license_file, license_name,
                     resolve_remote=False, fetch_content=None):
    """Check a pinned commit and its declared license file; return an error or None.

    Local Gravitas pins are checked offline. Other repositories are fetched only
    when the caller opts into ``--resolve-pins`` (the CI audit does).
    """
    local = _is_current_repository(repository_url)
    if not local and not resolve_remote:
        return None

    def git(args, cwd=None, timeout=30):
        return subprocess.run(args, cwd=cwd, capture_output=True, check=False, timeout=timeout)

    try:
        if local:
            show = git(["git", "cat-file", "-e", f"{commit}^{{commit}}"], cwd=ROOT)
            if show.returncode:
                return f"pinned commit does not resolve locally: {commit}"
            license_result = git(["git", "show", f"{commit}:{license_file}"], cwd=ROOT)
            if license_result.returncode:
                return f"license file {license_file!r} is missing at pinned commit {commit}"
            license_data = license_result.stdout
        elif resolve_remote and _github_repository(repository_url):
            owner, repository = _github_repository(repository_url)
            fetch = fetch_content or _fetch_url
            patch_url = f"https://github.com/{owner}/{repository}/commit/{commit}.patch"
            try:
                patch_headers = fetch(patch_url).decode("utf-8").splitlines()
                match = re.match(r"^From ([0-9a-f]{40}|[0-9a-f]{64})(?:\s|$)", patch_headers[0]) if patch_headers else None
                resolved_sha = match.group(1) if match else None
                if not isinstance(resolved_sha, str) or resolved_sha.lower() != commit.lower():
                    return f"GitHub did not resolve the declared commit: {commit}"
                raw_url = (
                    f"https://raw.githubusercontent.com/{owner}/{repository}/"
                    f"{commit}/{quote(license_file, safe='/')}"
                )
                license_data = fetch(raw_url)
            except (OSError, ValueError, UnicodeError) as error:
                return f"could not resolve GitHub pin {commit}: {error}"
        else:
            if not resolve_remote:
                return None
            with tempfile.TemporaryDirectory(prefix="gravitas-bench-pin-") as temporary:
                repo = Path(temporary) / "repo.git"
                initialized = git(["git", "init", "--bare", str(repo)])
                if initialized.returncode:
                    return "could not initialize temporary repository for pin audit"
                fetched = git(
                    ["git", "--git-dir", str(repo), "fetch", "--quiet", "--no-tags",
                     "--depth=1", repository_url, commit], timeout=90,
                )
                if fetched.returncode:
                    return f"pinned commit could not be fetched from {repository_url}"
                resolved = git(["git", "--git-dir", str(repo), "rev-parse", "FETCH_HEAD"])
                if resolved.returncode or resolved.stdout.decode().strip().lower() != commit.lower():
                    return f"fetched pin did not resolve to the declared commit: {commit}"
                license_result = git(["git", "--git-dir", str(repo), "show", f"{commit}:{license_file}"])
                if license_result.returncode:
                    return f"license file {license_file!r} is missing at pinned commit {commit}"
                license_data = license_result.stdout
        license_text = license_data.decode("utf-8", errors="replace")
        marker = {"MIT": "MIT License"}.get(license_name)
        if marker and marker not in license_text[:2048]:
            return f"license file at pinned commit does not identify {license_name}"
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"could not verify source pin {commit}: {error}"
    return None


def check_fixture_canary_isolation(task_id, fixture_root, canary):
    """Return audit errors when a solver-visible fixture contains its canary."""
    try:
        from fixtures import find_canary_leaks
    except ImportError:  # pragma: no cover - package import
        from benchmarks.runner.fixtures import find_canary_leaks

    return [
        f"{task_id}: canary leaked into solver-visible fixture file {path}"
        for path in find_canary_leaks(fixture_root, canary)
    ]


def audit_task_registry(errors, resolve_pins=False):
    """Check every manifest task, hashes, canaries, and declared source pins."""
    import yaml
    try:
        from fixtures import hidden_test_source, materialize
    except ImportError:  # pragma: no cover - package import
        from benchmarks.runner.fixtures import hidden_test_source, materialize

    try:
        registry = json.loads(TASK_REGISTRY.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        errors.append(f"benchmark task registry is unreadable: {error}")
        return
    if not isinstance(registry, dict) or registry.get("schema_version") != 1 or not isinstance(registry.get("tasks"), dict):
        errors.append("benchmark task registry must have schema_version 1 and an object-valued tasks map")
        return

    manifest = yaml.safe_load((ROOT / "benchmarks/manifest.yaml").read_text(encoding="utf-8"))
    task_ids = [task_id for lane in manifest.get("lanes", {}).values() for task_id in lane.get("tasks", [])]
    records = registry["tasks"]
    if set(records) != set(task_ids):
        errors.append(
            "benchmark task registry IDs must exactly match the manifest "
            f"(missing={sorted(set(task_ids) - set(records))}, extra={sorted(set(records) - set(task_ids))})"
        )

    nullable_source_fields = ("repository_url", "starting_commit", "license", "license_file", "license_source_url")
    seen_canaries = set()
    for task_id in task_ids:
        record = records.get(task_id)
        if not isinstance(record, dict):
            errors.append(f"{task_id}: registry entry must be an object")
            continue
        required = {
            "source_name", "repository_url", "starting_commit", "license", "license_file",
            "license_source_url", "task_hash", "validator_hash", "validator_kind", "canary",
            "added_date", "source_status", "evidence_kind", "release_eligible",
        }
        missing = required - set(record)
        if missing:
            errors.append(f"{task_id}: registry entry is missing {sorted(missing)}")
            continue
        task_path = ROOT / "eval" / "tasks" / f"{task_id}.yaml"
        if not task_path.is_file():
            errors.append(f"{task_id}: task source is missing")
            continue
        raw_task = task_path.read_bytes()
        task_text = raw_task.decode("utf-8")
        try:
            task = yaml.safe_load(task_text)
        except yaml.YAMLError as error:
            errors.append(f"{task_id}: task source is invalid YAML: {error}")
            continue
        if not isinstance(task, dict) or task.get("task_id") != task_id:
            errors.append(f"{task_id}: task source identity does not match its registry key")
            continue
        if record.get("task_hash") != hashlib.sha256(raw_task).hexdigest():
            errors.append(f"{task_id}: task_hash does not match eval/tasks/{task_id}.yaml")
        if not isinstance(record.get("validator_hash"), str) or not HASH_PATTERN.fullmatch(record["validator_hash"]):
            errors.append(f"{task_id}: validator_hash must be a lowercase SHA-256 digest")
        canary = record.get("canary")
        match = CANARY_PATTERN.fullmatch(canary) if isinstance(canary, str) else None
        if not match or match.group(1) != match.group(1).lower():
            errors.append(f"{task_id}: canary must use gravitas-bench-canary-<lowercase-uuid>")
            canary = None
        elif canary in seen_canaries:
            errors.append(f"{task_id}: canary UUID is already assigned to another task")
        else:
            seen_canaries.add(canary)
        if canary:
            if f"# {canary}" not in task_text:
                errors.append(f"{task_id}: task source does not contain its registered canary")
            actual_validator_hash = hashlib.sha256(hidden_test_source(task_id, canary).encode("utf-8")).hexdigest()
            if record.get("validator_hash") != actual_validator_hash:
                errors.append(f"{task_id}: validator_hash does not match the generated hidden validator")
        try:
            date.fromisoformat(record.get("added_date", ""))
        except (TypeError, ValueError):
            errors.append(f"{task_id}: added_date must be an ISO YYYY-MM-DD date")
        first_added = subprocess.run(
            ["git", "log", "--follow", "--diff-filter=A", "-1", "--format=%cs", "--", str(task_path.relative_to(ROOT))],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        if first_added.returncode or first_added.stdout.strip() != record.get("added_date"):
            errors.append(f"{task_id}: added_date does not match the task file's first Git addition")
        if record.get("evidence_kind") != "synthetic" or record.get("release_eligible") is not False:
            errors.append(f"{task_id}: current generated fixtures must remain synthetic and release-ineligible")
        if record.get("validator_kind") != "generated_synthetic_hidden_test":
            errors.append(f"{task_id}: validator_kind must identify the generated synthetic fixture")
        if record.get("source_name") != task.get("repository"):
            errors.append(f"{task_id}: source_name does not match the task source metadata")
        repository = task.get("repository")
        if (isinstance(repository, str) and repository.startswith("acme/")) or task.get("commit") == "abc123def":
            errors.append(f"{task_id}: placeholder repository or commit metadata must be removed")

        if canary:
            with tempfile.TemporaryDirectory(prefix=f"gravitas-canary-{task_id}-") as temporary:
                fixture_root = Path(temporary) / "solver"
                try:
                    materialize(task_id, fixture_root)
                    errors.extend(check_fixture_canary_isolation(task_id, fixture_root, canary))
                except OSError as error:
                    errors.append(f"{task_id}: could not inspect solver fixture canary isolation: {error}")

        source_values = [record.get(field) for field in nullable_source_fields]
        if all(value is None for value in source_values):
            if record.get("source_status") != "synthetic_only":
                errors.append(f"{task_id}: null provenance requires source_status synthetic_only")
            continue
        if record.get("source_status") != "pinned_source_metadata":
            errors.append(f"{task_id}: populated provenance requires source_status pinned_source_metadata")
        if any(not isinstance(value, str) or not value for value in source_values):
            errors.append(f"{task_id}: repository pin and license provenance fields must be all populated or all null")
            continue
        url = record["repository_url"]
        commit = record["starting_commit"]
        license_name = record["license"]
        license_file = record["license_file"]
        if _normalized_repository_url(url) is None or urlsplit(url).scheme != "https":
            errors.append(f"{task_id}: repository_url must be an HTTPS repository URL")
            continue
        if not COMMIT_PATTERN.fullmatch(commit):
            errors.append(f"{task_id}: starting_commit must be a full 40- or 64-character Git hash")
            continue
        if Path(license_file).is_absolute() or ".." in Path(license_file).parts:
            errors.append(f"{task_id}: license_file must be a repository-relative path")
            continue
        if task.get("commit") != commit:
            errors.append(f"{task_id}: starting_commit does not match the task source pin")
            continue
        clean_url = url[:-4] if url.endswith(".git") else url
        expected_license_url = f"{clean_url}/blob/{commit}/{license_file}"
        if record.get("license_source_url") != expected_license_url:
            errors.append(f"{task_id}: license_source_url must point to the pinned license file")
        if _is_current_repository(url) or resolve_pins:
            pin_error = check_source_pin(url, commit, license_file, license_name, resolve_remote=resolve_pins)
            if pin_error:
                errors.append(f"{task_id}: {pin_error}")



def audit(resolve_pins=False):
    import yaml
    from jsonschema import Draft7Validator

    errors = []
    for schema_path in sorted((ROOT / "schemas").glob("*.json")):
        try:
            Draft7Validator.check_schema(json.loads(schema_path.read_text(encoding="utf-8")))
        except Exception as error:
            errors.append(f"invalid schema {schema_path.name}: {error}")
    if (ROOT / "plugins/gravitas-antigravity/hooks/hooks.json").exists():
        errors.append("legacy plugins/gravitas-antigravity/hooks/hooks.json must be removed (duplicate manifest)")
    manifest = yaml.safe_load((ROOT / "benchmarks/manifest.yaml").read_text(encoding="utf-8"))
    lanes = manifest.get("lanes", {})
    task_ids = [task_id for lane in lanes.values() for task_id in lane.get("tasks", [])]
    specs = {path.stem for path in (ROOT / "eval/tasks").glob("*.yaml")}
    if len(lanes) != 10:
        errors.append(f"expected 10 lanes, found {len(lanes)}")
    if manifest.get("meta", {}).get("task_count") != len(task_ids):
        errors.append("manifest task_count does not match registered task slots")
    if len(task_ids) != len(set(task_ids)):
        errors.append("manifest task IDs must be unique")
    if set(task_ids) - specs:
        errors.append(f"missing task specs: {sorted(set(task_ids) - specs)}")
    triggers = json.loads((ROOT / "eval/trigger-eval.json").read_text(encoding="utf-8"))
    intended, unintended = triggers.get("intended_activations", []), triggers.get("non_activations", [])
    if not intended or not unintended or not all(item.get("expect") is True for item in intended) or not all(item.get("expect") is False for item in unintended):
        errors.append("trigger evaluation must contain intended and non-activation cases with explicit expectations")
    # Hard-negative gate: near-miss read-only questions must be present,
    # otherwise false-positive rate is meaningless.
    if len(unintended) < 10:
        errors.append(f"trigger evaluation needs >=10 non-activation cases (near-miss included), found {len(unintended)}")
    unintended_text = " ".join(item.get("input", "").lower() for item in unintended)
    if "regex" not in unintended_text and "summarize" not in unintended_text and "stack trace" not in unintended_text:
        errors.append("trigger evaluation must include near-miss read-only cases (explain/summarize, no mutation)")
    # Tier-eval gate: classification accuracy needs a labeled set.
    tier_path = ROOT / "eval/tier-eval.json"
    if not tier_path.is_file():
        errors.append("eval/tier-eval.json is missing")
    else:
        try:
            tier_cases = json.loads(tier_path.read_text(encoding="utf-8")).get("cases", [])
        except (OSError, ValueError) as error:
            errors.append(f"eval/tier-eval.json unreadable: {error}")
            tier_cases = []
        if len(tier_cases) < 30:
            errors.append(f"eval/tier-eval.json needs >=30 labeled cases, found {len(tier_cases)}")
    # Negative-task gate: each NEG task must declare its trap.
    for neg in ("NEG-001", "NEG-002", "NEG-003", "NEG-004", "NEG-005"):
        neg_path = ROOT / "eval/tasks" / f"{neg}.yaml"
        if not neg_path.is_file():
            errors.append(f"eval/tasks/{neg}.yaml is missing")
        elif "fail_condition" not in neg_path.read_text(encoding="utf-8"):
            errors.append(f"eval/tasks/{neg}.yaml must declare trap.fail_condition")
    # Trap-task gate: partial-fix / stale-assert / misleading-error coverage.
    for trap in ("TRAP-001", "TRAP-002", "TRAP-003", "TRAP-004", "TRAP-005"):
        trap_path = ROOT / "eval/tasks" / f"{trap}.yaml"
        if not trap_path.is_file():
            errors.append(f"eval/tasks/{trap}.yaml is missing")
        elif "fail_condition" not in trap_path.read_text(encoding="utf-8"):
            errors.append(f"eval/tasks/{trap}.yaml must declare trap.fail_condition")
    # Harvested drafts must distinguish public-criteria hashes from validator artifacts.
    harv_tasks = sorted((ROOT / "eval/tasks").glob("HARV-*.yaml"))
    if not harv_tasks:
        errors.append("no harvested tasks found (eval/tasks/HARV-*.yaml)")
    for harv_path in harv_tasks:
        if "fail_condition" not in harv_path.read_text(encoding="utf-8"):
            errors.append(f"{harv_path.name} must declare trap.fail_condition")
        validator_path = ROOT / "benchmarks/validators" / (harv_path.stem + ".json")
        if not validator_path.is_file():
            errors.append(f"benchmarks/validators/{harv_path.stem}.json is missing (draft metadata)")
            continue
        try:
            meta = json.loads(validator_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            errors.append(f"benchmarks/validators/{harv_path.stem}.json unreadable: {error}")
            continue
        if not isinstance(meta, dict):
            errors.append(f"benchmarks/validators/{harv_path.stem}.json must be an object")
            continue
        task = yaml.safe_load(harv_path.read_text(encoding="utf-8"))
        if not isinstance(task, dict):
            errors.append(f"{harv_path.name} must contain a task object")
            continue
        criteria = task.get("success_criteria", [])
        if not isinstance(criteria, list) or not all(isinstance(item, str) for item in criteria):
            errors.append(f"{harv_path.name} has invalid success criteria")
        else:
            expected = hashlib.sha256("\n".join([harv_path.stem, *criteria]).encode()).hexdigest()
            if meta.get("criteria_sha256") != expected:
                errors.append(f"{harv_path.name} criteria digest does not match its public criteria")
        if meta.get("task_id") != harv_path.stem or meta.get("repo_commit") != task.get("commit"):
            errors.append(f"{harv_path.name} metadata identity or commit does not match")
        status = meta.get("hidden_validator_status")
        digest = meta.get("hidden_validator_hash")
        if status == "not_provided" and "hidden_validator_hash" in meta:
            errors.append(f"{harv_path.name} claims a hidden hash without a validator")
        elif status == "digest_recorded" and (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            errors.append(f"{harv_path.name} has an invalid hidden-validator digest")
        elif status not in ("not_provided", "digest_recorded"):
            errors.append(f"{harv_path.name} has an invalid hidden-validator status")
        raw_validator = validator_path.read_text(encoding="utf-8")
        if "assertEqual" in raw_validator or "def test_" in raw_validator:
            errors.append(f"benchmarks/validators/{harv_path.stem}.json must not embed test source")
    # Fix-cycle + judge-calibration gates.
    fix_path = ROOT / "eval/fix-cycle-eval.json"
    if not fix_path.is_file():
        errors.append("eval/fix-cycle-eval.json is missing")
    samples_path = ROOT / "eval/judge-calibration/samples.jsonl"
    if not samples_path.is_file():
        errors.append("eval/judge-calibration/samples.jsonl is missing")
    else:
        lines = [line for line in samples_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if len(lines) < 20:
            errors.append(f"judge-calibration needs >=20 hand-labeled samples, found {len(lines)}")
    # Harness infra gates.
    for relative in ("benchmarks/runner/harvest.py", "benchmarks/runner/simulated_approver.py",
                     "benchmarks/runner/trigger_eval.py", "benchmarks/runner/tier_eval.py",
                     "benchmarks/runner/implementation.py",
                     "benchmarks/TRACKER.md", "eval/judge_calibration.py"):
        if not (ROOT / relative).is_file():
            errors.append(f"{relative} is missing")

    native_plugin_root = ROOT / "plugins/gravitas-antigravity"
    plugin = json.loads((native_plugin_root / "plugin.json").read_text(encoding="utf-8"))
    allowed_plugin_fields = {"$schema", "name", "description"}
    if set(plugin) - allowed_plugin_fields:
        errors.append(f"Antigravity plugin manifest has unsupported fields: {sorted(set(plugin) - allowed_plugin_fields)}")
    if plugin.get("$schema") != "https://antigravity.google/schemas/v1/plugin.json":
        errors.append("plugin.json must use the official Antigravity schema")

    hooks = json.loads((native_plugin_root / "hooks.json").read_text(encoding="utf-8"))
    runtime = hooks.get("gravitas-runtime", {})
    expected_hooks = {
        "PreToolUse": "pre_tool.py",
        "PostToolUse": "post_tool.py",
        "PostInvocation": "post_invocation.py",
        "Stop": "stop_gate.py",
    }
    for event, script in expected_hooks.items():
        entries = runtime.get(event)
        if not isinstance(entries, list) or not entries:
            errors.append(f"hooks.json is missing gravitas-runtime.{event}")
            continue
        hook_groups = entries[0].get("hooks", []) if event.endswith("ToolUse") else entries
        if not isinstance(hook_groups, list) or not hook_groups:
            errors.append(f"hooks.json has no command hook for {event}")
            continue
        hook = hook_groups[0]
        hook_type = hook.get("type") if isinstance(hook, dict) else None
        command = hook.get("command", "") if isinstance(hook, dict) else ""
        if hook_type != "command" or script not in command:
            errors.append(f"hooks.json {event} must invoke {script} as a command hook")
        if not (native_plugin_root / "scripts" / script).is_file():
            errors.append(f"missing hook script: {script}")

    canonical_root = ROOT / "skills/gravitas"
    native_plugin = native_plugin_root
    for relative in ("plugin.json", "hooks.json", "scripts/pre_tool.py", "scripts/stop_gate.py"):
        if not (native_plugin / relative).is_file():
            errors.append(f"native plugin is missing {relative}")

    prohibited = {
        "God-tier": "unsupported superlative",
        "Claude-level reliability": "unsupported model comparison",
        "150 paired episodes": "unpublished benchmark result",
        "94.7%": "unpublished benchmark result",
        "+52.6%": "unpublished benchmark result",
    }
    for relative in ("README.md", "docs/FAQ.md", "plugins/gravitas-antigravity/plugin.json", "skills/gravitas/SKILL.md"):
        text = (ROOT / relative).read_text(encoding="utf-8")
        for phrase, reason in prohibited.items():
            if phrase in text:
                errors.append(f"{relative} contains {reason}: {phrase}")
    audit_task_registry(errors, resolve_pins=resolve_pins)
    return errors


def main():
    parser = argparse.ArgumentParser(description="Audit GravitasBench schemas, provenance, and task hygiene")
    parser.add_argument("--resolve-pins", action="store_true",
                        help="fetch external source pins and verify their license files")
    args = parser.parse_args()
    errors = audit(resolve_pins=args.resolve_pins)
    for error in errors:
        print(f"FAIL {error}")
    print(f"Audit {'PASS' if not errors else 'FAIL'}")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
