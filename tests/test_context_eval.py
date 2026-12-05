"""Integrity checks for the public context retrieval diagnostic."""
import json
import hashlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
RUNNER = ROOT / "benchmarks/runner"
sys.path.insert(0, str(RUNNER))
from context_eval import evaluate, local_file


class ContextEvaluationTests(unittest.TestCase):
    def test_recorded_result_retains_dataset_provenance(self):
        dataset = ROOT / "benchmarks/context_eval/cases.json"
        report = json.loads((dataset.parent / "result-e6b9a5d.json").read_text())
        self.assertEqual(report["dataset_sha256"], hashlib.sha256(dataset.read_bytes()).hexdigest())
        self.assertFalse(report["publication_eligible"])
        self.assertEqual(report["evidence_kind"], "development_diagnostic")
        cases = json.loads(dataset.read_text())["cases"]
        self.assertGreaterEqual(len(cases), 10)
        self.assertEqual(report["summary"]["ranked"]["cases"], len(cases))
        for method in ("ranked", "same_directory"):
            self.assertEqual(report["summary"][method]["hits"],
                             sum(len(row[method]["hits"]) for row in report["cases"]))
            self.assertEqual(report["summary"][method]["labels"],
                             sum(row[method]["relevant_count"] for row in report["cases"]))
            self.assertAlmostEqual(report["summary"][method]["micro_precision"],
                                   report["summary"][method]["hits"] /
                                   report["summary"][method]["retrieved"])
            self.assertAlmostEqual(report["summary"][method]["micro_recall"],
                                   report["summary"][method]["hits"] /
                                   report["summary"][method]["labels"])

    def test_labels_must_be_real_direct_imports_and_paths_stay_inside_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "module.py").write_text("def run(): pass\n")
            (root / "caller.py").write_text("from module import run\n")
            (root / "unrelated.py").write_text("value = 1\n")
            case = {"id": "one", "target": "module.py", "relevant": ["caller.py"]}
            row = evaluate(root, [case], 2)[0]
            self.assertIn("caller.py", row["ranked"]["hits"])
            self.assertEqual(row["ranked"]["relevant_count"], 1)
            self.assertGreater(row["ranked"]["precision"], 0)
            self.assertEqual(row["ranked"]["recall"], 1.0)
            self.assertGreater(row["ranked"]["source_bytes"], 0)
            with self.assertRaisesRegex(ValueError, "not a direct import"):
                evaluate(root, [{**case, "relevant": ["unrelated.py"]}], 2)
            with self.assertRaises(ValueError):
                local_file(root, "../outside.py")
            with self.assertRaises(ValueError):
                evaluate(root, [case, case], 2)

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_pinned_repository_diagnostic_when_history_is_available(self):
        dataset = json.loads((ROOT / "benchmarks/context_eval/cases.json").read_text())
        exists = subprocess.run(["git", "cat-file", "-e", dataset["commit"] + "^{commit}"],
                                cwd=ROOT, capture_output=True, check=False)
        if exists.returncode:
            self.skipTest("pinned repository history unavailable in this checkout")
        result = subprocess.run([sys.executable, str(RUNNER / "context_eval.py"), "--repo", str(ROOT)],
                                cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        report = json.loads(result.stdout)
        self.assertFalse(report["publication_eligible"])
        self.assertEqual(report["repository_commit"], dataset["commit"])
        self.assertEqual(len(report["cases"]), len(dataset["cases"]))
        for row in report["cases"]:
            for name in ("ranked", "same_directory"):
                selected = row[name]["selected"]
                self.assertLessEqual(len(selected), report["limit"])
                self.assertEqual(len(selected), len(set(selected)))
                self.assertEqual(set(row[name]["hits"]), set(selected) & set(row["relevant"]))
                self.assertAlmostEqual(row[name]["precision"],
                                       len(row[name]["hits"]) / len(selected))
                self.assertAlmostEqual(row[name]["recall"],
                                       len(row[name]["hits"]) / len(row["relevant"]))


if __name__ == "__main__":
    unittest.main()
