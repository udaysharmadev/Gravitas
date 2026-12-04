"""Evaluator-side acceptance tests; not copied into the candidate workspace."""
# gravitas-bench-canary-e6af104d-8832-4453-a11b-b5d8a42c21fe -- public leakage marker; this is not a holdout.
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
workspace = Path(sys.argv.pop(1)).resolve()
sys.path.insert(0, str(workspace / "plugins/gravitas-antigravity/scripts"))
from gravitas_evidence import criterion_states, is_fresh


class FreshnessAcceptance(unittest.TestCase):
    def setUp(self):
        self.passed = {"source": "validator", "timestamp": "2026-01-02T00:00:00+00:00"}

    def test_unknown_write_times_never_prove_freshness(self):
        for invalid in (None, "", "not-a-time", 42):
            for order in (0, 1):
                with self.subTest(invalid=invalid, order=order):
                    write = {"source": "write", "file": "a.py", "timestamp": invalid}
                    events = [self.passed, write] if order else [write, self.passed]
                    self.assertFalse(is_fresh(self.passed, events))
        self.assertFalse(is_fresh(self.passed, [{"source": "write", "file": "a.py"}, self.passed]))

    def test_well_formed_events_keep_their_ordering(self):
        before = {"source": "write", "timestamp": "2026-01-01T00:00:00+00:00"}
        after = {"source": "write", "timestamp": "2026-01-03T00:00:00+00:00"}
        self.assertTrue(is_fresh(self.passed, [before, self.passed]))
        self.assertFalse(is_fresh(self.passed, [self.passed, after]))
        self.assertTrue(is_fresh(self.passed, [self.passed, {"source": "read"}]))

    def test_unknown_write_prevents_criterion_credit(self):
        contract = {"acceptance_criteria": [{"id": "AC1", "statement": "works"}]}
        passed = {**self.passed, "validator_id": "unit", "criterion_ids": ["AC1"],
                  "verdict": "PASS", "exit_code": 0, "event_hash": "fixture"}
        self.assertEqual(criterion_states(contract, [passed])["AC1"]["status"], "PASS")
        self.assertNotEqual(criterion_states(contract, [passed, {"source": "write"}])["AC1"]["status"], "PASS")


if __name__ == "__main__":
    unittest.main(verbosity=2)
