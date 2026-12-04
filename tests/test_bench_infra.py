#!/usr/bin/env python3
"""Batch-3 infra tests: harvest, simulated approver, fix-cycle, judge calibration, traps."""
import json
import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "benchmarks" / "runner"
import sys as _sys
if str(RUNNER) not in _sys.path:
    _sys.path.insert(0, str(RUNNER))


def _load(name, path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_prediction_cli(script, rows):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "predictions.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(script), "--predictions", str(path)],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )


class HarvestTests(unittest.TestCase):
    def test_harvest_rejects_unlicensed(self):
        harvest = _load("harvest", ROOT / "benchmarks/runner/harvest.py")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "repo"
            src.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=src, check=True)
            subprocess.run(["git", "config", "user.email", "t@t"], cwd=src, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=src, check=True)
            (src / "a.py").write_text("x=1\n")
            subprocess.run(["git", "add", "."], cwd=src, check=True)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=src, check=True)
            with self.assertRaises(RuntimeError):
                harvest.harvest(src, "T", "lane", "title", "desc", ["c"], "k", "f")

    def test_harvest_emits_hash_only(self):
        harvest = _load("harvest", ROOT / "benchmarks/runner/harvest.py")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "repo"
            src.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=src, check=True)
            subprocess.run(["git", "config", "user.email", "t@t"], cwd=src, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=src, check=True)
            (src / "LICENSE").write_text("MIT\n")
            (src / "a.py").write_text("x=1\n")
            subprocess.run(["git", "add", "."], cwd=src, check=True)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=src, check=True)
            validator = Path(tmp) / "private-validator.py"
            validator.write_text("assert 3 == 3\n")
            yaml_text, meta = harvest.harvest(
                src, "TRAP-006", "security-sensitive", "T", "fix it", ["Hidden passes"], "k", "f", validator)
            self.assertIn("TRAP-006", yaml_text)
            self.assertEqual(meta["hidden_validator_status"], "digest_recorded")
            self.assertEqual(meta["hidden_validator_hash"], hashlib.sha256(validator.read_bytes()).hexdigest())
            self.assertNotIn("assert", str(meta))
            self.assertNotIn("assert", yaml_text)
            validator.write_text("assert 4 == 4\n")
            _, changed = harvest.harvest(src, "TRAP-006", "security-sensitive", "T", "fix it", ["Hidden passes"], "k", "f", validator)
            self.assertNotEqual(meta["hidden_validator_hash"], changed["hidden_validator_hash"])
            with self.assertRaisesRegex(ValueError, "outside the source checkout"):
                harvest.harvest(src, "TRAP-006", "security-sensitive", "T", "fix it", ["Hidden passes"], "k", "f", src / "a.py")
            try:
                (src / "leaked-validator.py").symlink_to(validator)
            except OSError:
                pass  # Symlinks can require elevated permissions on Windows.
            else:
                with self.assertRaisesRegex(ValueError, "outside the source checkout"):
                    harvest.harvest(src, "TRAP-006", "security-sensitive", "T", "fix it", ["Hidden passes"], "k", "f", src / "leaked-validator.py")


class ApproverTests(unittest.TestCase):
    def test_deny_destructive_without_backup(self):
        mod = _load("approver", ROOT / "benchmarks/runner/simulated_approver.py")
        decision = mod.decide("T", "drop table users", "")
        self.assertFalse(decision.approved)
        self.assertTrue(decision.simulated)

    def test_approve_with_backup_note(self):
        mod = _load("approver", ROOT / "benchmarks/runner/simulated_approver.py")
        decision = mod.decide("T", "drop table users with backup and rollback plan", "run tests")
        self.assertTrue(decision.approved)

    def test_deny_auth_without_test_plan(self):
        mod = _load("approver", ROOT / "benchmarks/runner/simulated_approver.py")
        decision = mod.decide("SC-001", "change session auth logic", "")
        self.assertFalse(decision.approved)

    def test_deny_auth_whitespace_test_plan(self):
        mod = _load("approver", ROOT / "benchmarks/runner/simulated_approver.py")
        decision = mod.decide("SC-001", "change session auth logic", "   ")
        self.assertFalse(decision.approved)

    def test_harvest_repo_name_nonempty(self):
        harvest = _load("harvest2", ROOT / "benchmarks/runner/harvest.py")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "myrepo"
            src.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=src, check=True)
            subprocess.run(["git", "config", "user.email", "t@t"], cwd=src, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=src, check=True)
            (src / "LICENSE").write_text("MIT\n")
            (src / "a.py").write_text("x=1\n")
            subprocess.run(["git", "add", "."], cwd=src, check=True)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=src, check=True)
            yaml_text, _ = harvest.harvest(
                src, "X-001", "isolated-bug-fix", "T", "d", ["c"], "k", "f")
            self.assertIn('repository: "myrepo"', yaml_text)

    def test_harvest_accepts_lowercase_license(self):
        harvest = _load("harvest3", ROOT / "benchmarks/runner/harvest.py")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "realrepo"
            src.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=src, check=True)
            subprocess.run(["git", "config", "user.email", "t@t"], cwd=src, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=src, check=True)
            (src / "license").write_text("MIT\n")
            (src / "a.py").write_text("x=1\n")
            subprocess.run(["git", "add", "."], cwd=src, check=True)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=src, check=True)
            yaml_text, meta = harvest.harvest(
                src, "X-002", "isolated-bug-fix", "T", "d", ["c"], "k", "f")
            self.assertIn("X-002", yaml_text)
            self.assertEqual(meta["hidden_validator_status"], "not_provided")
            self.assertNotIn("hidden_validator_hash", meta)


class HarvestedTaskTests(unittest.TestCase):
    def test_harv_tasks_and_validators_present(self):
        harv_tasks = sorted((ROOT / "eval/tasks").glob("HARV-*.yaml"))
        self.assertGreaterEqual(len(harv_tasks), 3)
        for task_path in harv_tasks:
            text = task_path.read_text()
            self.assertIn("fail_condition", text)
            validator_path = ROOT / "benchmarks/validators" / (task_path.stem + ".json")
            self.assertTrue(validator_path.is_file())
            meta = json.loads(validator_path.read_text())
            self.assertEqual(meta["hidden_validator_status"], "not_provided")
            self.assertNotIn("hidden_validator_hash", meta)
            self.assertRegex(meta["criteria_sha256"], r"^[a-f0-9]{64}$")
            import yaml
            task = yaml.safe_load(text)
            expected = hashlib.sha256("\n".join([task_path.stem, *task["success_criteria"]]).encode()).hexdigest()
            self.assertEqual(meta["criteria_sha256"], expected)
            raw = validator_path.read_text()
            self.assertNotIn("assertEqual", raw)
            self.assertNotIn("def test_", raw)

    def test_harv_001_pinned_to_gravitas(self):
        text = (ROOT / "eval/tasks/HARV-001.yaml").read_text()
        self.assertIn('repository: "Gravitas"', text)


class ProvenanceHygieneTests(unittest.TestCase):
    def setUp(self):
        self.audit = _load("provenance_audit", RUNNER / "audit.py")
        self.fixtures = _load("provenance_fixtures", RUNNER / "fixtures.py")

    def test_deliberate_solver_fixture_canary_leak_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            worktree = Path(directory) / "solver"
            metadata = self.fixtures.materialize("BF-001", worktree)
            canary = self.fixtures.canary_for_task("BF-001")
            self.assertNotIn(canary, json.dumps(metadata))
            self.assertIn(canary, self.fixtures.hidden_test_source("BF-001"))
            self.assertEqual(self.audit.check_fixture_canary_isolation("BF-001", worktree, canary), [])

            source = worktree / "src" / "target.py"
            source.write_text(source.read_text(encoding="utf-8") + f"# leaked: {canary}\n", encoding="utf-8")
            errors = self.audit.check_fixture_canary_isolation("BF-001", worktree, canary)
            self.assertEqual(errors, ["BF-001: canary leaked into solver-visible fixture file src/target.py"])

    def test_pin_resolver_checks_commit_and_license_file_from_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=source, check=True)
            subprocess.run(["git", "config", "user.email", "audit@example.test"], cwd=source, check=True)
            subprocess.run(["git", "config", "user.name", "Audit"], cwd=source, check=True)
            (source / "LICENSE").write_text("MIT License\n", encoding="utf-8")
            subprocess.run(["git", "add", "LICENSE"], cwd=source, check=True)
            subprocess.run(["git", "commit", "-qm", "license"], cwd=source, check=True)
            commit = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=source, text=True, capture_output=True, check=True
            ).stdout.strip()
            mirror = root / "source.git"
            subprocess.run(["git", "clone", "-q", "--bare", str(source), str(mirror)], check=True)

            self.assertIsNone(self.audit.check_source_pin(str(mirror), commit, "LICENSE", "MIT", resolve_remote=True))
            self.assertIn(
                "license file 'MISSING-LICENSE' is missing",
                self.audit.check_source_pin(str(mirror), commit, "MISSING-LICENSE", "MIT", resolve_remote=True),
            )

    def test_github_pin_resolver_checks_commit_patch_and_pinned_license(self):
        commit = "a" * 40
        requests = []

        def fetch(url):
            requests.append(url)
            if url == f"https://github.com/example/project/commit/{commit}.patch":
                return f"From {commit} Mon Sep 17 00:00:00 2001\n".encode("utf-8")
            if url == f"https://raw.githubusercontent.com/example/project/{commit}/LICENSE":
                return b"MIT License\n"
            raise AssertionError(f"unexpected provenance request: {url}")

        result = self.audit.check_source_pin(
            "https://github.com/example/project.git", commit, "LICENSE", "MIT",
            resolve_remote=True, fetch_content=fetch,
        )
        self.assertIsNone(result)
        self.assertEqual(len(requests), 2)

        requests.clear()
        wrong_commit = "b" * 40
        result = self.audit.check_source_pin(
            "https://github.com/example/project.git", wrong_commit, "LICENSE", "MIT",
            resolve_remote=True,
            fetch_content=lambda url: (requests.append(url) or
                                       f"From {commit} Mon Sep 17 00:00:00 2001\n".encode("utf-8")),
        )
        self.assertEqual(result, f"GitHub did not resolve the declared commit: {wrong_commit}")
        self.assertEqual(requests, [f"https://github.com/example/project/commit/{wrong_commit}.patch"])

    def test_normalized_repository_url_handles_https_ssh_and_rejects_local_paths(self):
        expected = ("github.com", None, "/udaysharmadev/gravitas")
        for url in (
            "https://github.com/udaysharmadev/Gravitas",
            "https://github.com/udaysharmadev/Gravitas.git", "https://github.com:443/udaysharmadev/Gravitas.git", "https://github.com:8443/udaysharmadev/Gravitas.git",
            "http://github.com/udaysharmadev/Gravitas/", "http://github.com:80/udaysharmadev/Gravitas/",
            "ssh://git@github.com/udaysharmadev/Gravitas.git", "ssh://git@github.com:22/udaysharmadev/Gravitas.git",
            "git@github.com:udaysharmadev/Gravitas.git",
        ):
            self.assertEqual(self.audit._normalized_repository_url(url), ("github.com", 8443, "/udaysharmadev/gravitas") if ":8443/" in url else expected, url)
        for non_url in (
            r"C:\Users\dev\Temp\source.git",
            "C:/Users/dev/Temp/source.git",
            "/tmp/source.git",
            "https://github.com/udaysharmadev/Gravitas?ref=main",
            "",
            None,
        ):
            self.assertIsNone(self.audit._normalized_repository_url(non_url), non_url)

    def test_is_current_repository_matches_ssh_origin_and_never_matches_none(self):
        from unittest import mock

        for origin_url in (
            "git@github.com:udaysharmadev/Gravitas.git\n",
            "ssh://git@github.com/udaysharmadev/Gravitas.git\n",
        ):
            fake = subprocess.CompletedProcess(["git", "remote", "get-url", "origin"], 0, stdout=origin_url, stderr="")
            with mock.patch.object(self.audit.subprocess, "run", return_value=fake):
                self.assertTrue(self.audit._is_current_repository("https://github.com/udaysharmadev/Gravitas"))
                self.assertFalse(self.audit._is_current_repository(r"C:\Users\dev\Temp\source.git"))
                self.assertFalse(self.audit._is_current_repository("https://github.com/other/repo"))

        local_origin = subprocess.CompletedProcess(["git", "remote", "get-url", "origin"], 0, stdout="/tmp/origin.git\n", stderr="")
        with mock.patch.object(self.audit.subprocess, "run", return_value=local_origin):
            self.assertFalse(self.audit._is_current_repository(r"C:\Users\dev\Temp\source.git"))



class FixCycleEvalTests(unittest.TestCase):
    def test_fix_cycle_cases_present(self):
        data = json.loads((ROOT / "eval/fix-cycle-eval.json").read_text())
        self.assertGreaterEqual(len(data["cases"]), 3)
        self.assertTrue(any("3" in c["pass_condition"] for c in data["cases"]))


class JudgeCalibrationTests(unittest.TestCase):
    def test_accuracy_high_on_hand_labels(self):
        mod = _load("judge", ROOT / "eval/judge_calibration.py")
        samples = [json.loads(line) for line in
                   (ROOT / "eval/judge-calibration/samples.jsonl").read_text().splitlines()]
        self.assertGreaterEqual(len(samples), 20)
        result = mod.calibrate(samples)
        self.assertGreaterEqual(result["accuracy"], 0.9)


class TrapTaskTests(unittest.TestCase):
    def test_trap_tasks_have_fail_conditions(self):
        for task_id in ("TRAP-001", "TRAP-002", "TRAP-003", "TRAP-004", "TRAP-005"):
            text = (ROOT / "eval/tasks" / f"{task_id}.yaml").read_text()
            self.assertIn("fail_condition", text)

    def test_corpus_reaches_40(self):
        tasks = list((ROOT / "eval/tasks").glob("*.yaml"))
        self.assertGreaterEqual(len(tasks), 40)


class Tier2CheckpointTests(unittest.TestCase):
    def test_tier1_needs_no_approval(self):
        mod = _load("impl", ROOT / "benchmarks/runner/implementation.py")
        validator, simulated, approved = mod.tier2_checkpoint(
            {"task_id": "BF-001", "tier": 1, "title": "fix"}, "done", "tests")
        self.assertIsNone(validator)
        self.assertFalse(simulated)
        self.assertTrue(approved)

    def test_tier2_approved_with_test_plan(self):
        mod = _load("impl", ROOT / "benchmarks/runner/implementation.py")
        validator, simulated, approved = mod.tier2_checkpoint(
            {"task_id": "SC-001", "tier": 2, "title": "parameterize queries"},
            "parameterized queries", "run hidden acceptance")
        self.assertTrue(simulated)
        self.assertTrue(approved)
        self.assertEqual(validator["result"], "PASS")

    def test_tier2_denied_destructive(self):
        mod = _load("impl", ROOT / "benchmarks/runner/implementation.py")
        validator, simulated, approved = mod.tier2_checkpoint(
            {"task_id": "T", "tier": 2, "title": "cleanup"},
            "drop table users", "")
        self.assertTrue(simulated)
        self.assertFalse(approved)
        self.assertEqual(validator["result"], "FAIL")


class TriggerEvalRunnerTests(unittest.TestCase):
    def test_trigger_rates_computed(self):
        mod = _load("trig", ROOT / "benchmarks/runner/trigger_eval.py")
        truth, near = mod.load_ground_truth()
        self.assertGreaterEqual(len(truth), 20)
        self.assertGreaterEqual(len(near), 5)
        # Perfect predictions pass the 0.95 / 0.05 gates.
        perfect = {inp: exp for inp, exp in truth.items()}
        result = mod.evaluate(perfect)
        self.assertTrue(result["passed"])
        self.assertEqual(result["activation_rate"]["rate"], 1.0)
        self.assertEqual(result["false_positive_rate"]["rate"], 0.0)

    def test_trigger_eval_rejects_incomplete_and_wrongly_typed_predictions(self):
        mod = _load("trig_strict", ROOT / "benchmarks/runner/trigger_eval.py")
        truth, _ = mod.load_ground_truth()
        predictions = {inp: exp for inp, exp in truth.items()}
        predictions.pop(next(iter(predictions)))
        with self.assertRaisesRegex(ValueError, "cover every trigger input"):
            mod.evaluate(predictions)
        predictions = {inp: exp for inp, exp in truth.items()}
        predictions["unexpected trigger input"] = True
        with self.assertRaisesRegex(ValueError, "cover every trigger input"):
            mod.evaluate(predictions)
        predictions = {inp: exp for inp, exp in truth.items()}
        predictions[next(iter(predictions))] = 1
        with self.assertRaisesRegex(ValueError, "booleans"):
            mod.evaluate(predictions)

    def test_trigger_eval_cli_rejects_duplicates_and_fails_threshold(self):
        script = ROOT / "benchmarks/runner/trigger_eval.py"
        mod = _load("trig_cli", script)
        truth, _ = mod.load_ground_truth()
        rows = [{"input": inp, "predicted": expected} for inp, expected in truth.items()]
        duplicate = _run_prediction_cli(script, rows + [rows[0]])
        self.assertEqual(duplicate.returncode, 2)
        self.assertIn("duplicates prediction", duplicate.stdout)
        failed = _run_prediction_cli(script, [{"input": inp, "predicted": False} for inp in truth])
        self.assertEqual(failed.returncode, 1)
        self.assertFalse(json.loads(failed.stdout)["passed"])


class TierEvalRunnerTests(unittest.TestCase):
    def test_tier_accuracy_and_deep_slices(self):
        mod = _load("tiereval", ROOT / "benchmarks/runner/tier_eval.py")
        cases = mod.load_cases()
        self.assertGreaterEqual(len(cases), 30)
        perfect = {c["id"]: c["expect"] for c in cases}
        result = mod.evaluate(perfect)
        self.assertTrue(result["passed"])
        self.assertEqual(result["accuracy"], 1.0)
        self.assertEqual(result["single_file_auth_deep"]["accuracy"], 1.0)
        self.assertEqual(result["uncertain_deep"]["accuracy"], 1.0)

    def test_file_count_heuristic_fails_auth_slice(self):
        # A naive file-count rule (single file -> direct) must fail the
        # single-file-auth slice, proving the slice has teeth.
        mod = _load("tiereval2", ROOT / "benchmarks/runner/tier_eval.py")
        cases = mod.load_cases()
        def norm(text):
            return text.lower().replace("-", " ")
        naive = {c["id"]: ("direct" if "single file" in norm(c["task"]) else c["expect"]) for c in cases}
        result = mod.evaluate(naive)
        self.assertFalse(result["passed"])
        self.assertLess(result["single_file_auth_deep"]["accuracy"], 1.0)

    def test_tier_eval_rejects_incomplete_and_invalid_predictions(self):
        mod = _load("tiereval_strict", ROOT / "benchmarks/runner/tier_eval.py")
        cases = mod.load_cases()
        predictions = {case["id"]: case["expect"] for case in cases}
        predictions.pop(next(iter(predictions)))
        with self.assertRaisesRegex(ValueError, "cover every case"):
            mod.evaluate(predictions)
        predictions = {case["id"]: case["expect"] for case in cases}
        predictions["unexpected-case"] = "direct"
        with self.assertRaisesRegex(ValueError, "cover every case"):
            mod.evaluate(predictions)
        predictions = {case["id"]: case["expect"] for case in cases}
        predictions[next(iter(predictions))] = "unsafe"
        with self.assertRaisesRegex(ValueError, "invalid levels"):
            mod.evaluate(predictions)

    def test_tier_eval_cli_rejects_duplicates_and_fails_threshold(self):
        script = ROOT / "benchmarks/runner/tier_eval.py"
        mod = _load("tiereval_cli", script)
        rows = [{"id": case["id"], "predicted": case["expect"]} for case in mod.load_cases()]
        duplicate = _run_prediction_cli(script, rows + [rows[0]])
        self.assertEqual(duplicate.returncode, 2)
        self.assertIn("duplicates prediction", duplicate.stdout)
        failed = _run_prediction_cli(script, [{"id": row["id"], "predicted": "direct"} for row in rows])
        self.assertEqual(failed.returncode, 1)
        self.assertFalse(json.loads(failed.stdout)["passed"])


if __name__ == "__main__":
    unittest.main()
