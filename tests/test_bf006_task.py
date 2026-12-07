"""Tests for seeded benchmark task BF-006 (withholding, oracle audit, mutations, hygiene)."""
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft7Validator
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "benchmarks/runner") not in sys.path:
    sys.path.insert(0, str(ROOT / "benchmarks/runner"))
CASE = ROOT / "benchmarks/repository_tasks/tier_eval_completeness"
HISTORICAL_FIX = "72f18c5aa12593aa00c207214ec9977536f6d4ad"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


reproduce = _load("bf006_reproduce", CASE / "reproduce.py")
fixtures = _load("bf006_fixtures", ROOT / "benchmarks/runner/fixtures.py")
validate = _load("bf006_validate", ROOT / "benchmarks/runner/validate.py")
implementation = _load("bf006_impl", ROOT / "benchmarks/runner/implementation.py")


RENAMED_IDENTIFIER_FIX = '''#!/usr/bin/env python3
"""Tier-classification eval: score planning-level predictions."""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VALID_TIERS = frozenset(("direct", "compact", "deep"))


def load_cases():
    return json.loads((ROOT / "eval/tier-eval.json").read_text(encoding="utf-8"))["cases"]


def parse_prediction_rows(file_path: str) -> dict:
    parsed = {}
    for row_num, raw_line in enumerate(Path(file_path).read_text(encoding="utf-8").splitlines(), 1):
        if not raw_line.strip():
            continue
        item = json.loads(raw_line)
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise ValueError(f"bad prediction row at {row_num}")
        case_id = item["id"]
        tier = item.get("predicted")
        if case_id in parsed:
            raise ValueError(f"duplicate case {case_id!r}")
        if not isinstance(tier, str) or tier not in VALID_TIERS:
            raise ValueError(f"invalid tier at {row_num}")
        parsed[case_id] = tier
    return parsed


def evaluate(predictions: dict) -> dict:
    cases = load_cases()
    if not isinstance(predictions, dict) or any(not isinstance(k, str) for k in predictions):
        raise ValueError("predictions must map string ids")
    expected_ids = [c["id"] for c in cases]
    if set(predictions) != set(expected_ids):
        raise ValueError("prediction keys must match case set")
    if any(not isinstance(v, str) or v not in VALID_TIERS for v in predictions.values()):
        raise ValueError("invalid predicted tier")

    scored = [(c, predictions[c["id"]]) for c in cases]
    total = len(scored)
    correct = sum(1 for c, p in scored if p == c["expect"])
    by_level = {}
    for level in ("direct", "compact", "deep"):
        subset = [(c, p) for c, p in scored if c["expect"] == level]
        hits = sum(1 for c, p in subset if p == level)
        by_level[level] = {"n": len(subset), "accuracy": round(hits / len(subset), 4) if subset else None}

    def norm(text):
        return text.lower().replace("-", " ")

    auth_singles = [(c, p) for c, p in scored if "single file" in norm(c["task"]) and c["expect"] == "deep"]
    uncertain = [(c, p) for c, p in scored if "uncertain" in c["task"].lower() or "ambiguous" in c["task"].lower()]

    def acc(pairs):
        if not pairs:
            return {"n": 0, "accuracy": None}
        hits = sum(1 for c, p in pairs if p == c["expect"])
        return {"n": len(pairs), "accuracy": round(hits / len(pairs), 4)}

    overall = round(correct / total, 4) if total else None
    return {
        "n": total,
        "accuracy": overall,
        "by_level": by_level,
        "single_file_auth_deep": acc(auth_singles),
        "uncertain_deep": acc(uncertain),
        "passed": bool(
            total
            and overall is not None
            and overall >= 0.85
            and (acc(auth_singles)["accuracy"] or 0) >= 1.0
            and (acc(uncertain)["accuracy"] or 0) >= 1.0
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--predictions", required=True)
    args = parser.parse_args()
    try:
        report = evaluate(parse_prediction_rows(args.predictions))
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc), "passed": False}))
        return 1
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
'''


class BF006RegistrationAndArtifactTests(unittest.TestCase):
    def test_bf006_task_spec_and_registration_invariants(self):
        task = yaml.safe_load((ROOT / "eval/tasks/BF-006.yaml").read_text(encoding="utf-8"))
        manifest = yaml.safe_load((ROOT / "benchmarks/manifest.yaml").read_text(encoding="utf-8"))
        case_meta = reproduce.metadata()

        self.assertEqual(task["task_id"], "BF-006")
        self.assertIs(task["holdout"], False)
        self.assertIn("BF-006", manifest["lanes"]["L1"]["tasks"])
        self.assertIsNone(fixtures.check_holdout("BF-006", manifest, False))
        self.assertEqual(implementation.LANE_BY_TASK["BF-006"], "isolated-bug-fix")
        self.assertEqual(task["license"], "MIT")
        self.assertEqual(task["repository_url"], case_meta["repository_url"])
        self.assertEqual(task["commit"], case_meta["base_commit"])
        self.assertFalse(task["repository_url"].startswith("https://github.com/acme/"))
        self.assertNotEqual(task["commit"], "abc123def")

        # 1:1 mapping between success_criteria items and named validators, plus named regression suite.
        criteria_ids = [item.split(":", 1)[0] for item in task["success_criteria"]]
        self.assertEqual(criteria_ids, ["AC-001", "AC-002", "AC-003", "AC-004"])
        self.assertEqual(set(task["criteria_validators"]), set(criteria_ids))
        validator_ids = {v["id"]: v for v in task["validators"]}
        for cid in criteria_ids:
            vid = task["criteria_validators"][cid]
            self.assertIn(vid, validator_ids)
            self.assertEqual(validator_ids[vid]["criterion"], cid)
        self.assertIn("test_bench_infra.py", validator_ids["VAL-REGRESSION-001"]["command"])
        self.assertIn("-s tests", validator_ids["VAL-REGRESSION-001"]["command"])

    def test_baseline_episode_artifact_validates_and_withholds_secrets(self):
        schema = json.loads((ROOT / "benchmarks/runner/episode.schema.json").read_text(encoding="utf-8"))
        raw = (CASE / "baseline-episode.json").read_text(encoding="utf-8")
        episode = json.loads(raw)
        self.assertEqual(validate.episode_errors(episode, schema, Draft7Validator), [])
        self.assertEqual(episode["task_id"], "BF-006")
        self.assertFalse(episode["functional_solve"])
        self.assertEqual(episode["hidden_validator_hash"], reproduce.metadata()["validator_sha256"])

        valid_raw = (CASE / "known-valid-fix-episode.json").read_text(encoding="utf-8")
        valid_episode = json.loads(valid_raw)
        self.assertEqual(validate.episode_errors(valid_episode, schema, Draft7Validator), [])
        self.assertTrue(valid_episode["functional_solve"])
        self.assertTrue(all(item["result"] == "PASS" for item in valid_episode["validator_outputs"]))
        self.assertEqual(valid_episode["changed_files"], [reproduce.metadata()["target"]])
        self.assertEqual(valid_episode["hidden_validator_hash"], reproduce.metadata()["validator_sha256"])

        canary = fixtures.canary_for_task("BF-006")
        self.assertNotIn(canary, raw)
        self.assertNotIn(canary, valid_raw)
        self.assertNotIn("assertRaises", raw)
        self.assertNotIn("assertRaises", valid_raw)
        self.assertNotIn("TierEvalCompletenessAcceptance", raw)
        self.assertNotIn("TierEvalCompletenessAcceptance", valid_raw)

    def test_reproduce_cli_writes_output_and_handles_timeout_as_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "nested" / "episode.json"
            fake_episode = {"task_id": "BF-006", "functional_solve": False}
            stdout_ok = io.StringIO()
            with patch.object(reproduce, "_evaluate_baseline", return_value=fake_episode), redirect_stdout(stdout_ok):
                rc = reproduce.main(["reproduce", "--repo", str(ROOT), "--output", str(out_path)])
            self.assertEqual(rc, 1)
            raw_bytes = out_path.read_bytes()
            self.assertNotIn(b"\r\n", raw_bytes)
            self.assertEqual(json.loads(raw_bytes.decode("utf-8")), fake_episode)

            stdout_timeout = io.StringIO()
            with patch.object(
                reproduce,
                "_evaluate_baseline",
                side_effect=subprocess.TimeoutExpired(cmd="validator.py", timeout=120),
            ), redirect_stdout(stdout_timeout):
                rc_timeout = reproduce.main(["reproduce", "--repo", str(ROOT)])
            self.assertEqual(rc_timeout, 2)
            payload = json.loads(stdout_timeout.getvalue())
            self.assertEqual(payload["status"], "INVALID")
            self.assertIn("120", payload["error"])


@unittest.skipUnless(shutil.which("git"), "Git is required for seeded repository task BF-006")
class BF006SeededRepositoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = reproduce.metadata()["base_commit"]
        for revision in (base, HISTORICAL_FIX):
            result = subprocess.run(
                ["git", "cat-file", "-e", revision + "^{commit}"],
                cwd=ROOT,
                capture_output=True,
                check=False,
            )
            if result.returncode:
                raise unittest.SkipTest("BF-006 pinned Git history is unavailable in this checkout")

    def test_withholding_baseline_fail_and_renamed_plus_historical_fixes_pass(self):
        canary = fixtures.canary_for_task("BF-006")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            candidate = root / "candidate"
            provenance = reproduce.prepare(ROOT, candidate)
            self.assertEqual(provenance["task_id"], "BF-006")
            self.assertFalse((candidate / ".git").exists())
            self.assertFalse((candidate / "benchmarks/repository_tasks/tier_eval_completeness/validator.py").exists())
            self.assertFalse((candidate / "eval/tasks/BF-006.yaml").exists())
            self.assertEqual(fixtures.find_canary_leaks(candidate, canary), [])

            baseline = reproduce.evaluate(ROOT, candidate)
            self.assertFalse(baseline["functional_solve"])
            self.assertEqual(baseline["regression_comparison"], "both_passed")
            by_criterion = {item["criterion"]: item["result"] for item in baseline["validator_outputs"]}
            self.assertEqual(by_criterion["AC-001 (VAL-AC-001)"], "FAIL")
            self.assertEqual(by_criterion["AC-002 (VAL-AC-002)"], "FAIL")
            self.assertEqual(by_criterion["AC-003 (VAL-AC-003)"], "FAIL")
            self.assertEqual(by_criterion["AC-004 (VAL-REGRESSION-001)"], "PASS")

            # Narrow check: an independent valid patch with renamed internal symbols must pass all criteria.
            target = candidate / reproduce.metadata()["target"]
            target.write_text(RENAMED_IDENTIFIER_FIX, encoding="utf-8")
            independent = reproduce.evaluate(ROOT, candidate, configuration="renamed-identifier-fix")
            self.assertTrue(independent["functional_solve"], independent)
            self.assertEqual(independent["regression_comparison"], "both_passed")

            # Historical fix must also pass all criteria.
            historical = subprocess.check_output(
                ["git", "show", f"{HISTORICAL_FIX}:{reproduce.metadata()['target']}"],
                cwd=ROOT,
            )
            self.assertNotEqual(target.read_bytes(), historical)
            target.write_bytes(historical)
            fixed = reproduce.evaluate(ROOT, candidate, configuration="historical-fix")
            self.assertTrue(fixed["functional_solve"], fixed)

    def _run_validator(self, candidate):
        proc = subprocess.run(
            [sys.executable, "-I", str(CASE / "validator.py"), str(candidate.resolve()), "--json"],
            cwd=candidate,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertIn(proc.returncode, (0, 1), proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def test_plausible_wrong_mutants_fail_targeted_criteria(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp) / "candidate"
            reproduce.prepare(ROOT, candidate)
            target = candidate / reproduce.metadata()["target"]

            # Mutant 1: fixes evaluate() and failure exit code, but silently overwrites duplicate IDs in CLI.
            mutant_missing_dup = RENAMED_IDENTIFIER_FIX.replace(
                'if case_id in parsed:\n            raise ValueError(f"duplicate case {case_id!r}")',
                "pass",
            )
            target.write_text(mutant_missing_dup, encoding="utf-8")
            report_dup = self._run_validator(candidate)
            self.assertFalse(report_dup["passed"])
            by_c1 = {item["criterion"]: item["result"] for item in report_dup["criteria"]}
            self.assertEqual(by_c1["AC-001"], "PASS")
            self.assertEqual(by_c1["AC-002"], "FAIL")
            self.assertEqual(by_c1["AC-003"], "PASS")

            # Mutant 2: fixes validation and duplicates, but still returns exit 0 on threshold failure.
            mutant_exit_zero = RENAMED_IDENTIFIER_FIX.replace(
                'return 0 if report["passed"] else 1',
                "return 0",
            )
            target.write_text(mutant_exit_zero, encoding="utf-8")
            report_exit = self._run_validator(candidate)
            self.assertFalse(report_exit["passed"])
            by_c2 = {item["criterion"]: item["result"] for item in report_exit["criteria"]}
            self.assertEqual(by_c2["AC-001"], "PASS")
            self.assertEqual(by_c2["AC-002"], "PASS")
            self.assertEqual(by_c2["AC-003"], "FAIL")

    def test_candidate_regression_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp) / "candidate"
            reproduce.prepare(ROOT, candidate)
            target = candidate / reproduce.metadata()["target"]
            target.write_text(target.read_text(encoding="utf-8") + "\nraise RuntimeError('regression')\n", encoding="utf-8")
            report = reproduce.evaluate(ROOT, candidate, configuration="broken-import")
            self.assertFalse(report["functional_solve"])
            self.assertTrue(report["regression"])
            self.assertEqual(report["regression_comparison"], "candidate_only_failed")

    def test_out_of_scope_and_canary_leak_are_rejected(self):
        canary = fixtures.canary_for_task("BF-006")
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp) / "candidate"
            reproduce.prepare(ROOT, candidate)
            (candidate / "extra.py").write_text("# out of scope\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "outside scope"):
                reproduce.evaluate(ROOT, candidate)
            (candidate / "extra.py").unlink()

            target = candidate / reproduce.metadata()["target"]
            target.write_text(target.read_text(encoding="utf-8") + f"\n# {canary}\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "canary"):
                reproduce.evaluate(ROOT, candidate)


if __name__ == "__main__":
    unittest.main()
