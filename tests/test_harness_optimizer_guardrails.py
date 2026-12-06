"""Offline preflight checks for the research-only harness optimizer."""
import json
from pathlib import Path
import unittest

from benchmarks.harness_optimizer_guardrails import promotion_disposition, validate_candidate


ROOT = Path(__file__).parents[1]


class HarnessOptimizerGuardrailTests(unittest.TestCase):
    def validate(self, **overrides):
        values = {
            "changed_paths": ["skills/gravitas/references/recovery.md"],
            "selected_task_ids": ["DEV-001"],
            "development_task_ids": ["DEV-001", "DEV-002"],
            "holdout_task_ids": ["HOLD-001"],
        }
        values.update(overrides)
        return validate_candidate(**values)

    def test_accepts_one_scoped_candidate_on_development_tasks(self):
        self.assertIsNone(self.validate())

    def test_rejects_holdout_or_unknown_task_selection(self):
        with self.assertRaisesRegex(ValueError, "holdout"):
            self.validate(selected_task_ids=["HOLD-001"])
        with self.assertRaisesRegex(ValueError, "subset"):
            self.validate(selected_task_ids=["OTHER-001"])
        with self.assertRaisesRegex(ValueError, "unique"):
            self.validate(selected_task_ids=["DEV-001", "DEV-001"])
        with self.assertRaisesRegex(ValueError, "disjoint"):
            self.validate(holdout_task_ids=["DEV-001"])

    def test_rejects_immutable_security_and_preflight_paths(self):
        for path in (
            "plugins/gravitas-antigravity/scripts/gravitas_policy.py",
            "plugins/gravitas-antigravity/scripts/validator_runner.py",
            "adapters/opencode/permissions/custom.json",
            "benchmarks/harness_optimizer_guardrails.py",
        ):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "immutable"):
                self.validate(changed_paths=[path])

    def test_rejects_multiple_candidates_and_ambiguous_paths(self):
        with self.assertRaisesRegex(ValueError, "one candidate"):
            self.validate(candidate_count=2)
        for path in ("../outside.py", "/absolute.py", "src\\module.py"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "repository-relative"):
                self.validate(changed_paths=[path])

    def test_successful_result_still_requires_human_review(self):
        self.assertEqual(promotion_disposition(
            prediction_met=True, no_regressions=True, overhead_within_budget=True,
        ), "review_required")
        self.assertEqual(promotion_disposition(
            prediction_met=True, no_regressions=False, overhead_within_budget=True,
        ), "rejected")

    def test_example_matches_strict_development_only_schema(self):
        import jsonschema

        schema_path = ROOT / "docs/research/harness-optimizer-experiment.schema.json"
        example_path = ROOT / "docs/research/harness-optimizer-example.json"
        schema = json.loads(schema_path.read_text())
        example = json.loads(example_path.read_text())
        jsonschema.Draft7Validator.check_schema(schema)
        jsonschema.validate(example, schema)
        self.assertEqual(example["evaluation"]["split"], "development")
        self.assertNotIn("holdout_task_ids", example["evaluation"])
        self.assertEqual(example["disposition"], "rejected")
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate({**example, "disposition": "promoted"}, schema)
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate({
                **example,
                "evaluation": {**example["evaluation"], "holdout_task_ids": ["HOLD-001"]},
            }, schema)


if __name__ == "__main__":
    unittest.main()
