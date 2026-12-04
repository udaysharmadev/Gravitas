"""Offline real-repository fixture integrity and behavior."""
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("repository_fixture", ROOT / "benchmarks/runner/repository_fixture.py")
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class ArchiveSafetyTests(unittest.TestCase):
    def test_execution_redacts_local_paths_from_report_output(self):
        workspace = Path("/private/tmp/gravitas-candidate")
        completed = Mock(returncode=0, stdout=str(workspace) + "\nRan 3 tests in 0.007s\n",
                         stderr=str(fixture.CASE))
        with patch.object(fixture.subprocess, "run", return_value=completed):
            result = fixture.execute(["python", "check.py"], workspace)
        self.assertEqual(result["output"], "<workspace>\nRan 3 tests in <elapsed>s\n<evaluator>")

    def test_task_criteria_map_one_to_one_to_evaluator_tests(self):
        task = fixture.metadata()
        self.assertEqual(
            {item["validator_test"] for item in task["acceptance_criteria"]},
            {"test_unknown_write_times_never_prove_freshness",
             "test_well_formed_events_keep_their_ordering",
             "test_unknown_write_prevents_criterion_credit"},
        )
        self.assertFalse(task["holdout"])
        self.assertFalse(task["release_eligible"])
        self.assertEqual(task["evidence_kind"], "offline_repository_fixture")

    def test_duplicate_criterion_mapping_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp) / "case"
            shutil.copytree(fixture.CASE, case)
            task_path = case / "task.json"
            task = json.loads(task_path.read_text(encoding="utf-8"))
            task["acceptance_criteria"][1]["validator_test"] = task["acceptance_criteria"][0]["validator_test"]
            task_path.write_text(json.dumps(task), encoding="utf-8")
            with patch.object(fixture, "CASE", case), self.assertRaisesRegex(ValueError, "unique"):
                fixture.metadata()

    def test_regression_comparison_does_not_attribute_two_failures(self):
        for baseline, candidate, expected in (
            (True, True, "both_passed"), (True, False, "candidate_only_failed"),
            (False, True, "baseline_only_failed"), (False, False, "both_failed_unattributed"),
        ):
            with self.subTest(baseline=baseline, candidate=candidate):
                self.assertEqual(fixture.regression_comparison({"passed": baseline}, {"passed": candidate}), expected)

    def test_rejects_traversal_and_links_without_leaving_workspace(self):
        for name, kind in (("../outside", tarfile.REGTYPE), ("link", tarfile.SYMTYPE)):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                stream = io.BytesIO()
                with tarfile.open(fileobj=stream, mode="w") as archive:
                    item = tarfile.TarInfo(name)
                    item.type = kind
                    item.linkname = "../outside"
                    archive.addfile(item)
                target = Path(tmp) / "workspace"
                with self.assertRaises(ValueError):
                    fixture.unpack(stream.getvalue(), target)
                self.assertFalse(target.exists())
                self.assertFalse((Path(tmp) / "outside").exists())

    def test_validator_digest_is_checked_before_use(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp) / "case"
            shutil.copytree(fixture.CASE, case)
            (case / "validator.py").write_text("changed")
            with patch.object(fixture, "CASE", case), self.assertRaisesRegex(ValueError, "digest"):
                fixture.metadata()


@unittest.skipUnless(shutil.which("git"), "Git is required for the offline repository fixture")
class RealRepositoryFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for revision in (fixture.metadata()["base_commit"], "3b65560a8fbd079111e30bc699d56229306420fe"):
            result = subprocess.run(["git", "cat-file", "-e", revision + "^{commit}"],
                                    cwd=ROOT, capture_output=True, check=False)
            if result.returncode:
                raise unittest.SkipTest("fixture demonstration history is unavailable in this checkout")

    @unittest.skipIf(os.name == "nt", "pinned historical suite depends on POSIX shell executables in PATH")
    def test_baseline_and_two_distinct_fixes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second = root / "candidate", root / "replica"
            provenance = fixture.prepare(ROOT, first)
            canary = fixture.metadata()["canary"].encode("utf-8")
            self.assertNotIn("canary", provenance)
            self.assertEqual(provenance, fixture.prepare(ROOT, second))
            self.assertEqual(fixture.files(first), fixture.files(second))
            self.assertFalse((first / ".git").exists())
            self.assertFalse((first / "benchmarks/repository_tasks/evidence_freshness/validator.py").exists())
            self.assertFalse((first / "benchmarks/repository_tasks/evidence_freshness/task.json").exists())
            self.assertFalse(any(canary in path.read_bytes() for path in first.rglob("*") if path.is_file()))
            baseline = fixture.evaluate(ROOT, first)
            self.assertFalse(baseline["acceptance"]["passed"])
            self.assertTrue(baseline["regression"]["passed"], baseline["regression"]["output"])
            self.assertFalse(baseline["baseline"]["acceptance"]["passed"])
            self.assertTrue(baseline["baseline"]["regression"]["passed"])
            self.assertEqual(baseline["regression_comparison"], "both_passed")
            self.assertEqual(baseline["runner_sha256"], fixture.digest(Path(fixture.__file__).read_bytes()))
            self.assertEqual(baseline["regression_suite_sha256"],
                             fixture.digest((first / "tests/test_verification.py").read_bytes()))
            target = first / fixture.metadata()["target"]
            original = target.read_text()
            signature = "def is_fresh(entry: dict, evidence: list[dict]) -> bool:\n"
            self.assertEqual(original.count(signature), 1)
            alternative = signature + (
                '    if any(e.get("source") == "write" and parse_time(e.get("timestamp")) is None for e in evidence):\n'
                '        return False\n'
            )
            target.write_text(original.replace(signature, alternative))
            independent = fixture.evaluate(ROOT, first)
            self.assertTrue(independent["passed"], independent)
            historical = subprocess.check_output([
                "git", "show", "3b65560a8fbd079111e30bc699d56229306420fe:" + fixture.metadata()["target"]
            ], cwd=ROOT)
            self.assertNotEqual(target.read_bytes(), historical)
            target.write_bytes(historical)
            self.assertTrue(fixture.evaluate(ROOT, first)["passed"])

    @unittest.skipIf(os.name == "nt", "pinned historical suite depends on POSIX shell executables in PATH")
    def test_mutation_oracle_rejects_narrow_and_overbroad_fixes(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp) / "candidate"
            fixture.prepare(ROOT, candidate)
            target = candidate / fixture.metadata()["target"]
            original = target.read_text()
            signature = "def is_fresh(entry: dict, evidence: list[dict]) -> bool:\n"
            self.assertEqual(original.count(signature), 1)
            mutants = {
                "narrow": '    if any(e.get("source") == "write" and e.get("timestamp") is None for e in evidence):\n'
                          '        return False\n',
                "overbroad": '    if any(e.get("source") == "write" for e in evidence):\n'
                             '        return False\n',
            }
            for name, body in mutants.items():
                with self.subTest(mutant=name):
                    target.write_text(original.replace(signature, signature + body))
                    report = fixture.evaluate(ROOT, candidate)
                    self.assertFalse(report["acceptance"]["passed"], report["acceptance"])

    @unittest.skipIf(os.name == "nt", "pinned historical regression suite is currently POSIX-only")
    def test_reproduce_saves_non_model_baseline_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "reproduction.json"
            summary = fixture.reproduce(ROOT, output)
            report = json.loads(output.read_text(encoding="utf-8"))
            repeated = Path(tmp) / "reproduction-repeat.json"
            fixture.reproduce(ROOT, repeated)
            self.assertEqual(summary["status"], "REPRODUCED")
            self.assertEqual(summary["sha256"], fixture.digest(output.read_bytes()))
            self.assertEqual(output.read_bytes(), repeated.read_bytes())
            self.assertEqual(report["artifact_type"], "offline_reproduction_report")
            self.assertEqual(report["evidence_kind"], "offline_repository_fixture_reproduction")
            self.assertTrue(report["reproduced_baseline_failure"])
            self.assertIsNone(report["model_trajectory"])
            self.assertFalse(report["holdout"])
            self.assertFalse(report["release_eligible"])
            self.assertFalse(report["model_comparison"])
            self.assertEqual(len(report["output_normalization"]), 2)

    @unittest.skipIf(os.name == "nt", "pinned historical suite depends on POSIX shell executables in PATH")
    def test_candidate_regression_failure_is_compared_against_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp) / "candidate"
            fixture.prepare(ROOT, candidate)
            target = candidate / fixture.metadata()["target"]
            target.write_text(target.read_text() + "\nraise RuntimeError('candidate import failure')\n")
            report = fixture.evaluate(ROOT, candidate)
            self.assertTrue(report["baseline"]["regression"]["passed"])
            self.assertFalse(report["regression"]["passed"])
            self.assertFalse(report["passed"])
            self.assertEqual(report["regression_comparison"], "candidate_only_failed")

    def test_baseline_setup_error_is_not_credited_as_bug_reproduction(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp) / "candidate"
            fixture.prepare(ROOT, candidate)
            error = {"passed": False, "exit_code": 1, "output": "ImportError: missing dependency"}
            success = {"passed": True, "exit_code": 0, "output": "OK"}
            with patch.object(fixture, "execute", side_effect=[error, success]) as execute:
                with self.assertRaisesRegex(ValueError, "did not reproduce"):
                    fixture.evaluate(ROOT, candidate)
                self.assertEqual(execute.call_count, 2)

    def test_out_of_scope_changes_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp) / "candidate"
            fixture.prepare(ROOT, candidate)
            (candidate / "extra.txt").write_text("not allowed")
            with self.assertRaisesRegex(ValueError, "outside scope"):
                fixture.evaluate(ROOT, candidate)
            (candidate / "extra.txt").unlink()
            (candidate / "extra-dir").mkdir()
            with self.assertRaisesRegex(ValueError, "outside scope"):
                fixture.evaluate(ROOT, candidate)


if __name__ == "__main__":
    unittest.main()
