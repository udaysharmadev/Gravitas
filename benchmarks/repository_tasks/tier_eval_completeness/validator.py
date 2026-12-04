"""Evaluator-side acceptance tests for BF-006; not copied into the candidate workspace."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

WORKSPACE = Path(".")
VALIDATOR_CRITERIA = {
    "test_evaluate_rejects_incomplete_extra_and_invalid_levels": ("AC-001", "VAL-AC-001"),
    "test_cli_rejects_duplicate_and_invalid_prediction_rows": ("AC-002", "VAL-AC-002"),
    "test_cli_exits_nonzero_when_threshold_fails": ("AC-003", "VAL-AC-003"),
}


def _load_tier_eval():
    path = WORKSPACE / "benchmarks/runner/tier_eval.py"
    spec = importlib.util.spec_from_file_location("candidate_tier_eval", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load tier_eval module from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_cli(rows):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "predictions.jsonl"
        payload = "".join(json.dumps(row) + "\n" for row in rows)
        path.write_text(payload, encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-B", str(WORKSPACE / "benchmarks/runner/tier_eval.py"), "--predictions", str(path)],
            cwd=WORKSPACE,
            capture_output=True,
            text=True,
            check=False,
        )


class TierEvalCompletenessAcceptance(unittest.TestCase):
    def setUp(self):
        self.tier_eval = _load_tier_eval()
        self.cases = self.tier_eval.load_cases()
        self.complete = {case["id"]: case["expect"] for case in self.cases}

    # VAL-AC-001 -> AC-001
    def test_evaluate_rejects_incomplete_extra_and_invalid_levels(self):
        missing = dict(self.complete)
        missing.pop(next(iter(missing)))
        with self.assertRaises(ValueError):
            self.tier_eval.evaluate(missing)

        extra = dict(self.complete)
        extra["unexpected-case-id"] = "direct"
        with self.assertRaises(ValueError):
            self.tier_eval.evaluate(extra)

        invalid = dict(self.complete)
        invalid[next(iter(invalid))] = "unsafe"
        with self.assertRaises(ValueError):
            self.tier_eval.evaluate(invalid)

        result = self.tier_eval.evaluate(dict(self.complete))
        self.assertTrue(result["passed"])
        self.assertEqual(result["accuracy"], 1.0)

    # VAL-AC-002 -> AC-002
    def test_cli_rejects_duplicate_and_invalid_prediction_rows(self):
        base_rows = [{"id": case["id"], "predicted": case["expect"]} for case in self.cases]

        duplicate = _run_cli(base_rows + [base_rows[0]])
        self.assertNotEqual(duplicate.returncode, 0, "duplicate case ID was accepted")

        invalid_level = _run_cli([{"id": base_rows[0]["id"], "predicted": "unsafe"}, *base_rows[1:]])
        self.assertNotEqual(invalid_level.returncode, 0, "invalid prediction level was accepted")

        malformed = _run_cli([{"predicted": "direct"}, *base_rows[1:]])
        self.assertNotEqual(malformed.returncode, 0, "missing id row was accepted")

    # VAL-AC-003 -> AC-003
    def test_cli_exits_nonzero_when_threshold_fails(self):
        failing_rows = [{"id": case["id"], "predicted": "direct"} for case in self.cases]
        failed = _run_cli(failing_rows)
        self.assertNotEqual(failed.returncode, 0, "threshold failure exited 0")
        payload = json.loads(failed.stdout)
        self.assertIs(payload["passed"], False)

        passing_rows = [{"id": case["id"], "predicted": case["expect"]} for case in self.cases]
        passed = _run_cli(passing_rows)
        self.assertEqual(passed.returncode, 0, f"valid passing predictions exited {passed.returncode}")
        self.assertIs(json.loads(passed.stdout)["passed"], True)


def _run_structured():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TierEvalCompletenessAcceptance)
    result = unittest.TestResult()
    suite.run(result)
    failed = {}
    for test, trace in result.failures + result.errors:
        lines = [line.strip() for line in trace.splitlines() if line.strip()]
        summary = next((line for line in reversed(lines) if ":" in line), lines[-1] if lines else "failed")
        failed[test._testMethodName] = summary
    criteria_results = []
    for method, (criterion_id, validator_id) in VALIDATOR_CRITERIA.items():
        passed = method not in failed
        criteria_results.append({
            "criterion": criterion_id,
            "validator_id": validator_id,
            "test": method,
            "result": "PASS" if passed else "FAIL",
            "output": f"{validator_id} passed" if passed else f"{validator_id} failed: {failed[method]}",
        })
    print(json.dumps({
        "passed": result.wasSuccessful(),
        "criteria": criteria_results,
    }, indent=2))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        raise SystemExit("usage: validator.py <workspace> [--json]")
    WORKSPACE = Path(args[0]).resolve()
    if "--json" in args[1:]:
        raise SystemExit(_run_structured())
    sys.argv = [sys.argv[0]]
    unittest.main(verbosity=2)

# gravitas-bench-canary-4d1388b6-37e0-4e71-9d11-b55b8a6ba7ef
