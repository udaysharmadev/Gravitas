"""End-to-end completion receipt checks, including stale-to-fresh evidence."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
CLI = ROOT / "gravitas_cli.py"
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"


class ProofReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home_temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.home = Path(self.home_temp.name)
        self.env = os.environ.copy()
        self.env["HOME"] = str(self.home)

        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "user.email", "proof@example.test"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "user.name", "Proof Test"], cwd=self.root, check=True)
        (self.root / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "module.py"], cwd=self.root, check=True)
        subprocess.run(["git", "commit", "-qm", "initial"], cwd=self.root, check=True)

        self.validator = [sys.executable, "-c", "pass"]
        contract = {
            "task_id": "ghp_abcdefghijklmno",
            "mode": "implement",
            "objective": "receipt fixture",
            "acceptance_criteria": [{
                "id": "AC-001", "statement": "module validates", "validators": ["proof-tests"],
            }],
            "required_validators": ["proof-tests"],
            "validators": [{
                "id": "proof-tests", "command": self.validator,
                "criterion_ids": ["AC-001"],
            }],
        }
        initialized = subprocess.run(
            [sys.executable, str(SCRIPTS / "init_session.py"), "--task-id", "proof-demo",
             "--contract-json", json.dumps(contract)],
            cwd=self.root, env=self.env, text=True, capture_output=True, check=False,
        )
        self.assertEqual(initialized.returncode, 0, initialized.stderr)
        self.session = self.root / json.loads(initialized.stdout)["session_dir"]
        self.receipt = self.root / ".gravitas" / "proof.json"

    def tearDown(self):
        self.temp.cleanup()
        self.home_temp.cleanup()

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(CLI), *map(str, args)], cwd=self.root, env=self.env,
            text=True, capture_output=True, check=False,
        )

    def run_validator(self):
        result = self.cli(
            "validator", "--session-dir", self.session, "--validator-id", "proof-tests",
            "--criterion-id", "AC-001", "--", *self.validator,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_stale_receipt_is_incomplete_then_fresh_receipt_verifies(self):
        self.run_validator()
        (self.root / "module.py").write_text("VALUE = 2\n", encoding="utf-8")

        stale = self.cli("proof", "--session-dir", self.session, "--json", "--output", self.receipt)
        self.assertEqual(stale.returncode, 0, stale.stderr)
        stale_receipt = json.loads(stale.stdout)
        self.assertEqual(stale_receipt["status"], "INCOMPLETE")
        self.assertEqual(stale_receipt["criteria"][0]["status"], "PENDING")
        self.assertNotIn("ghp_abcdefghijklmno", stale.stdout)
        self.assertNotIn(str(self.root), stale.stdout)

        stale_verification = self.cli("proof", "--session-dir", self.session, "--verify", self.receipt)
        self.assertEqual(stale_verification.returncode, 0, stale_verification.stdout)
        self.assertTrue(json.loads(stale_verification.stdout)["valid"])
        self.assertEqual(json.loads(stale_verification.stdout)["status"], "INCOMPLETE")

        self.run_validator()
        old_receipt = self.cli("proof", "--session-dir", self.session, "--verify", self.receipt)
        self.assertNotEqual(old_receipt.returncode, 0)
        self.assertFalse(json.loads(old_receipt.stdout)["valid"])

        fresh = self.cli("proof", "--session-dir", self.session, "--json", "--output", self.receipt)
        self.assertEqual(fresh.returncode, 0, fresh.stderr)
        fresh_receipt = json.loads(fresh.stdout)
        self.assertEqual(fresh_receipt["status"], "VERIFIED")
        self.assertTrue(fresh_receipt["evidence_freshness"]["all_criteria_fresh_pass"])
        self.assertTrue(fresh_receipt["evidence_freshness"]["all_required_validators_fresh_pass"])

        verified = self.cli("proof", "--session-dir", self.session, "--verify")
        self.assertEqual(verified.returncode, 0, verified.stdout)
        self.assertTrue(json.loads(verified.stdout)["valid"])
        self.assertEqual(json.loads(verified.stdout)["status"], "VERIFIED")

    def test_receipt_self_digest_rejects_tampering(self):
        incomplete = self.cli("proof", "--session-dir", self.session, "--json", "--output", self.receipt)
        self.assertEqual(incomplete.returncode, 0, incomplete.stderr)
        value = json.loads(self.receipt.read_text(encoding="utf-8"))
        value["status"] = "VERIFIED"
        self.receipt.write_text(json.dumps(value), encoding="utf-8")
        result = self.cli("proof", "--session-dir", self.session, "--verify", self.receipt)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["reason"], "receipt_digest_mismatch")

    def test_human_output_does_not_include_contract_text_or_paths(self):
        result = self.cli("proof", "--session-dir", self.session)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Gravitas Proof: INCOMPLETE", result.stdout)
        self.assertNotIn(str(self.root), result.stdout)
        self.assertNotIn("receipt fixture", result.stdout)


if __name__ == "__main__":
    unittest.main()
