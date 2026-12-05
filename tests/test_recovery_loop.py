"""Deterministic recovery-loop state and evidence-linking regressions."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft7Validator

import test_runtime
from evidence_chain import append_evidence
from gravitas_policy import decide
from recovery_loop import add_hypothesis, add_sample, classify_sample, record_reproducer, status

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / "plugins/gravitas-antigravity/scripts"


class RecoveryLoopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cwd = Path(self.temp.name)
        code = "from pathlib import Path; raise SystemExit(0 if Path('fixed').exists() else 1)"
        self.command = [sys.executable, "-c", code]
        result = test_runtime.run_script(
            "init_session.py", None, "--task-id", "recovery",
            "--contract-json", json.dumps({
                "mode": "debug", "objective": "repair the seeded failure",
                "acceptance_criteria": [{"id": "AC-001", "statement": "the seeded behavior passes"}],
                "reproducers": [{"id": "seeded", "command": self.command,
                                 "criterion_ids": ["AC-001"]}],
            }), cwd=self.cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.session = self.cwd / ".gravitas/sessions/recovery"

    def hypothesis(self, identifier="H1", *, failure_class="wrong_context",
                   discriminator="the declared seeded behavior test"):
        return add_hypothesis(
            self.session, hypothesis_id=identifier,
            claim="the missing guard causes the failing behavior",
            discriminator=discriminator,
            criterion_id="AC-001", reproducer_id="seeded", failure_class=failure_class)

    def repro(self, phase, hypothesis_id="H1", sample_id=None):
        args = ["--session-dir", str(self.session), "--criterion-id", "AC-001",
                "--reproducer-id", "seeded", "--phase", phase,
                "--hypothesis-id", hypothesis_id]
        if sample_id:
            args += ["--sample-id", sample_id]
        return test_runtime.run_script("repro_runner.py", None, *args, "--", *self.command,
                                       cwd=self.cwd)

    def cli(self, *args):
        env = os.environ.copy()
        env["HOME"] = str(self.cwd / ".test-user-home")
        return subprocess.run([sys.executable, str(ROOT / "gravitas_cli.py"), *args],
                              text=True, capture_output=True, cwd=self.cwd, env=env,
                              check=False)

    def record(self, hypothesis_id, phase, verdict, sample_id=None):
        entry = {
            "source": "reproducer", "criterion_ids": ["AC-001"],
            "reproducer_id": "seeded", "hypothesis_id": hypothesis_id,
            "phase": phase, "verdict": verdict, "evidence": "seeded recovery test",
        }
        if sample_id:
            entry["recovery_sample_id"] = sample_id
        return record_reproducer(self.session, append_evidence(self.session, entry))

    def test_seeded_failure_is_linked_and_pass_sends_loop_to_verification(self):
        self.hypothesis()
        before = self.repro("before")
        self.assertNotEqual(before.returncode, 0, before.stderr)
        before_record = json.loads(before.stdout)
        self.assertEqual(before_record["verdict"], "FAIL")
        self.assertEqual(status(self.session)["phase"], "patch")

        sample = add_sample(self.session, "H1")
        self.assertEqual(sample["sample_id"], "P1")
        (self.cwd / "fixed").write_text("guarded\n", encoding="utf-8")
        after = self.repro("after", sample_id="P1")
        self.assertEqual(after.returncode, 0, after.stderr)
        after_record = json.loads(after.stdout)
        self.assertEqual(after_record["recovery"]["event_hash"], after_record["event_hash"])

        entries = [json.loads(line) for line in (self.session / "evidence.jsonl").read_text().splitlines()]
        linked = [entry for entry in entries if entry.get("hypothesis_id") == "H1"]
        self.assertEqual([(entry["phase"], entry["verdict"]) for entry in linked],
                         [("before", "FAIL"), ("after", "PASS")])
        self.assertEqual(linked[0]["event_hash"], linked[1]["previous_event_hash"])
        schema = json.loads((ROOT / "schemas/evidence.schema.json").read_text())
        for entry in linked:
            Draft7Validator(schema).validate(entry)
        snapshot = status(self.session)
        self.assertEqual(snapshot["phase"], "confirmed")
        self.assertIn("owned validators", snapshot["next_action"])

    def test_failed_sample_requires_classification_and_records_next_action(self):
        self.hypothesis()
        self.assertNotEqual(self.repro("before").returncode, 0)
        add_sample(self.session, "H1")
        failed = self.repro("after", sample_id="P1")
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(status(self.session)["phase"], "classify")

        action = classify_sample(self.session, "H1", "P1", "wrong_context")
        self.assertEqual(action["next_action"],
                         "Run `gravitas scout` on the failing symbol and changed files, then revise the hypothesis using that ranked context.")
        sample = add_sample(self.session, "H1")
        self.assertEqual(sample["sample_id"], "P2")
        self.assertIn("gravitas scout", sample["next_action"])
        self.assertIn("--sample-id P2 --phase after", sample["next_action"])

    def test_two_cycle_and_three_sample_caps_terminate(self):
        self.hypothesis()
        self.record("H1", "before", "FAIL")
        for category in ("model_error", "wrong_tool", "regression"):
            sample_id = add_sample(self.session, "H1")["sample_id"]
            self.record("H1", "after", "FAIL", sample_id)
            classify_sample(self.session, "H1", sample_id, category)
        with self.assertRaisesRegex(ValueError, "patch-sample limit"):
            add_sample(self.session, "H1")
        self.assertEqual(status(self.session)["phase"], "stopped")

        self.hypothesis("H2", discriminator="the regression points to a different cause")
        self.record("H2", "before", "FAIL")
        with self.assertRaisesRegex(ValueError, "diagnosis-cycle limit"):
            self.hypothesis("H3")

    def test_cli_registers_hypothesis_and_reports_status(self):
        result = self.cli(
            "recovery", "--session-dir", str(self.session), "hypothesis",
            "--hypothesis-id", "H1", "--claim", "missing guard",
            "--discriminator", "seeded behavior test", "--criterion-id", "AC-001",
            "--reproducer-id", "seeded", "--failure-class", "bad_hypothesis")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        result = self.cli("recovery", "--session-dir", str(self.session), "status")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout)["phase"], "baseline")

    def test_bad_hypothesis_requires_a_changed_discriminator(self):
        self.hypothesis(failure_class="bad_hypothesis")
        before = self.repro("before")
        self.assertNotEqual(before.returncode, 0, before.stderr)
        result = json.loads(before.stdout)
        expected = "Register a competing hypothesis with a different discriminator or declared reproducer."
        self.assertEqual(result["recovery"]["next_action"], expected)
        self.assertEqual(status(self.session)["phase"], "replan")

        with self.assertRaisesRegex(ValueError, "must change its discriminator"):
            self.hypothesis("H2", failure_class="wrong_context")
        self.hypothesis("H2", failure_class="wrong_context", discriminator="a different behavior check")
        self.assertEqual(status(self.session)["phase"], "baseline")

    def test_issue_control_and_treatment_signals_select_direct_and_replan(self):
        control = decide({"files": 1})
        treatment = decide({"repeated_failures": 2, "localization_uncertain": True,
                            "validator_failure": "diagnosis-changed"})
        self.assertEqual(control["planning"], "direct")
        self.assertEqual(treatment["planning"], "replan")
        self.assertIn("repeated-failure", treatment["reason_codes"])

    def test_unlinked_or_corrupt_state_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "contract-declared reproducer"):
            add_hypothesis(self.session, hypothesis_id="H1", claim="cause",
                           discriminator="different test", criterion_id="AC-001",
                           reproducer_id="missing", failure_class="bad_hypothesis")
        (self.session / "hypotheses.json").write_text("{bad json", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unreadable"):
            status(self.session)

    def test_hypothesis_cannot_claim_an_unlinked_evidence_hash(self):
        self.hypothesis()
        self.record("H1", "before", "FAIL")
        path = self.session / "hypotheses.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["hypotheses"][0]["baseline"]["event_hash"] = "0" * 64
        path.write_text(json.dumps(state), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "not linked"):
            status(self.session)


if __name__ == "__main__":
    unittest.main()
