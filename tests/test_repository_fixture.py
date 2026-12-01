"""Offline real-repository fixture integrity and behavior."""
import importlib.util
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("repository_fixture", ROOT / "benchmarks/runner/repository_fixture.py")
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class ArchiveSafetyTests(unittest.TestCase):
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

    @unittest.skipIf(os.name == "nt", "pinned historical base_commit regression suite predates Windows make_bin portability")
    def test_baseline_and_two_distinct_fixes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second = root / "candidate", root / "replica"
            provenance = fixture.prepare(ROOT, first)
            self.assertEqual(provenance, fixture.prepare(ROOT, second))
            self.assertEqual(fixture.files(first), fixture.files(second))
            self.assertFalse((first / ".git").exists())
            self.assertFalse((first / "benchmarks/repository_tasks/evidence_freshness/validator.py").exists())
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

    @unittest.skipIf(os.name == "nt", "pinned historical base_commit regression suite predates Windows make_bin portability")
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
