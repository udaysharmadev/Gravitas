"""Tests for Gravitas auto-swarm trigger and autonomous model/effort selection."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from gravitas_swarm import (
    BUDGET_PROFILES,
    EFFORT_LEVELS,
    MODEL_TIERS,
    SWARM_ROLES,
    plan_swarm,
    plan_swarm_for_contract,
    select_role_profile,
)


def cli(*args: str, cwd: Path = ROOT):
    return subprocess.run(
        [sys.executable, str(ROOT / "gravitas_cli.py"), *args],
        text=True,
        capture_output=True,
        cwd=cwd,
        check=False,
    )


class AutoSwarmTriggerTests(unittest.TestCase):
    def test_trivial_and_localized_tasks_stay_single_agent(self):
        for signals in (
            {"trivial": True, "files": 1},
            {"files": 1, "uncertainty": "low"},
            {"read_only": True, "files": 2},
        ):
            with self.subTest(signals=signals):
                plan = plan_swarm(signals)
                self.assertFalse(plan["should_swarm"])
                self.assertEqual(plan["mode"], "single-agent")
                self.assertIsNone(plan["recommended_command"])
                self.assertEqual(plan["recommended_roster"], [])
                self.assertIn("single-agent-sufficient", plan["reason_codes"])

    def test_complex_and_lengthy_signals_trigger_swarm(self):
        cases = [
            ({"security": True}, "deep-planning-required"),
            ({"independent_workstreams": 2}, "multiple-independent-workstreams"),
            ({"files": 4}, "multi-file-complexity"),
            ({"files": 3, "dependent_files": True}, "multi-file-complexity"),
            ({"files": 3, "shared_module": True}, "multi-file-complexity"),
            ({"criteria_count": 3}, "multiple-acceptance-criteria"),
            ({"lengthy": True}, "lengthy-execution"),
            ({"estimated_steps": 15}, "lengthy-execution"),
            ({"estimated_minutes": 20}, "lengthy-execution"),
            ({"multi_stage": True}, "multi-stage-workflow"),
            ({"architecture": True}, "architectural-scope"),
            ({"repeated_failures": 2}, "replan-escalation"),
            ({"files": 2, "budget_profile": "team"}, "team-budget-profile"),
        ]
        for signals, expected_reason in cases:
            with self.subTest(signals=signals):
                plan = plan_swarm(signals)
                self.assertTrue(plan["should_swarm"], f"expected swarm for {signals}")
                self.assertEqual(plan["mode"], "swarm")
                self.assertEqual(plan["recommended_command"], "/swarm")
                self.assertIn(expected_reason, plan["reason_codes"])
                self.assertTrue(plan["recommended_roster"])
                # Verifier is always included in a swarm roster
                roles = [entry["role"] for entry in plan["recommended_roster"]]
                self.assertIn("verifier", roles)

    def test_parallel_workstreams_assign_share_workspace_and_respect_caps(self):
        plan = plan_swarm({"independent_workstreams": 5}, budget_profile="balanced")
        impl = next(entry for entry in plan["recommended_roster"] if entry["role"] == "implementer")
        self.assertEqual(impl["count"], 3)
        self.assertEqual(impl["workspace"], "share")

        team_plan = plan_swarm({"independent_workstreams": 5}, budget_profile="team")
        team_impl = next(entry for entry in team_plan["recommended_roster"] if entry["role"] == "implementer")
        self.assertEqual(team_impl["count"], 4)
        self.assertEqual(team_impl["workspace"], "share")

        single_impl_plan = plan_swarm({"files": 4, "independent_workstreams": 1})
        single_impl = next(entry for entry in single_impl_plan["recommended_roster"] if entry["role"] == "implementer")
        self.assertEqual(single_impl["count"], 1)
        self.assertEqual(single_impl["workspace"], "inherit")

    def test_readonly_complex_swarm_omits_implementer(self):
        plan = plan_swarm({"read_only": True, "broad_fanout": True, "files": 5})
        self.assertTrue(plan["should_swarm"])
        roles = [entry["role"] for entry in plan["recommended_roster"]]
        self.assertIn("explorer", roles)
        self.assertIn("architect", roles)
        self.assertIn("verifier", roles)
        self.assertNotIn("implementer", roles)

    def test_eco_budget_suppresses_moderate_swarm_but_allows_high_stakes(self):
        moderate = plan_swarm({"files": 4, "criteria_count": 3}, budget_profile="eco")
        self.assertFalse(moderate["should_swarm"])
        self.assertEqual(moderate["reason_codes"], ["eco-budget-single-agent"])

        high_stakes = plan_swarm({"security": True, "files": 4}, budget_profile="eco")
        self.assertTrue(high_stakes["should_swarm"])


class RoleModelEffortSelectionTests(unittest.TestCase):
    def test_explorer_escalation(self):
        base = select_role_profile("explorer", {"files": 2})
        self.assertEqual((base["model_tier"], base["effort"]), ("fast", "low"))

        uncertain = select_role_profile("researcher", {"uncertainty": "high"})
        self.assertEqual(uncertain["role"], "explorer")
        self.assertEqual((uncertain["model_tier"], uncertain["effort"]), ("fast", "medium"))

        broad_uncertain = select_role_profile("explorer", {"uncertainty": "high", "broad_fanout": True})
        self.assertEqual((broad_uncertain["model_tier"], broad_uncertain["effort"]), ("balanced", "medium"))

    def test_architect_defaults_and_bounded_stepdown(self):
        complex_arch = select_role_profile("architect", {"architecture": True})
        self.assertEqual((complex_arch["model_tier"], complex_arch["effort"]), ("frontier", "high"))

        bounded = select_role_profile("planner", {"files": 2, "uncertainty": "low"})
        self.assertEqual(bounded["role"], "architect")
        self.assertEqual((bounded["model_tier"], bounded["effort"]), ("balanced", "medium"))

    def test_implementer_scales_across_trivial_standard_and_critical(self):
        triv = select_role_profile("implementer", {"trivial": True})
        self.assertEqual((triv["model_tier"], triv["effort"]), ("fast", "low"))

        std = select_role_profile("coder", {"files": 2})
        self.assertEqual(std["role"], "implementer")
        self.assertEqual((std["model_tier"], std["effort"]), ("balanced", "medium"))

        replan = select_role_profile("implementer", {"repeated_failures": 2})
        self.assertEqual((replan["model_tier"], replan["effort"]), ("balanced", "high"))

        critical = select_role_profile("builder", {"security": True})
        self.assertEqual((critical["model_tier"], critical["effort"]), ("frontier", "high"))

    def test_verifier_scales_with_surface_and_risk(self):
        std = select_role_profile("verifier", {"files": 2})
        self.assertEqual((std["model_tier"], std["effort"]), ("balanced", "medium"))

        wide = select_role_profile("reviewer", {"files": 4})
        self.assertEqual(wide["role"], "verifier")
        self.assertEqual((wide["model_tier"], wide["effort"]), ("balanced", "high"))

        critical = select_role_profile("auditor", {"migration": True})
        self.assertEqual((critical["model_tier"], critical["effort"]), ("frontier", "high"))

    def test_quota_low_graceful_stepdown_preserves_high_effort(self):
        plan = plan_swarm(
            {"security": True, "broad_fanout": True, "uncertainty": "high", "files": 5},
            quota_low=True,
        )
        self.assertTrue(plan["quota_low"])
        self.assertIn("quota-low-fallback", plan["reason_codes"])

        # Frontier roles step down to balanced while preserving high effort
        for role in ("architect", "implementer", "verifier"):
            profile = plan["role_profiles"][role]
            self.assertEqual(profile["model_tier"], "balanced", f"{role} should step down from frontier")
            self.assertEqual(profile["effort"], "high", f"{role} should preserve high effort")
            self.assertIn("quota-low-step-down", profile["reason_codes"])

        # Explorer steps down from balanced -> fast
        explorer = plan["role_profiles"]["explorer"]
        self.assertEqual(explorer["model_tier"], "fast")
        self.assertIn("quota-low-step-down", explorer["reason_codes"])

    def test_invalid_role_raises_value_error(self):
        with self.assertRaises(ValueError):
            select_role_profile("nonexistent-role", {})

    def test_all_outputs_use_valid_enumerations(self):
        for budget in BUDGET_PROFILES:
            for quota_low in (False, True):
                plan = plan_swarm({"files": 5, "security": True}, budget_profile=budget, quota_low=quota_low)
                self.assertIn(plan["coordinator"]["model_tier"], MODEL_TIERS)
                self.assertIn(plan["coordinator"]["effort"], EFFORT_LEVELS)
                for role in SWARM_ROLES:
                    profile = plan["role_profiles"][role]
                    self.assertIn(profile["model_tier"], MODEL_TIERS)
                    self.assertIn(profile["effort"], EFFORT_LEVELS)


class ContractAndCliSwarmPlanTests(unittest.TestCase):
    def test_plan_swarm_for_contract_derives_signals(self):
        contract = {
            "mode": "migration",
            "objective": "Migrate auth tables",
            "acceptance_criteria": [{"id": "AC-1"}, {"id": "AC-2"}, {"id": "AC-3"}],
            "allowed_write_scope": ["db/", "auth/", "api/", "tests/"],
            "policy": {"uncertainty": "high", "blast_radius": "subsystem"},
            "budget": "deep",
        }
        plan = plan_swarm_for_contract(contract)
        self.assertTrue(plan["should_swarm"])
        self.assertEqual(plan["budget_profile"], "deep")
        self.assertEqual(plan["role_profiles"]["architect"]["model_tier"], "frontier")
        self.assertEqual(plan["role_profiles"]["verifier"]["model_tier"], "frontier")
        self.assertIn("deep-planning-required", plan["reason_codes"])
        self.assertIn("multiple-acceptance-criteria", plan["reason_codes"])

    def test_cli_decide_preserves_default_schema_and_supports_with_swarm(self):
        plain = cli("decide", "--signals", '{"files": 5, "security": true}')
        self.assertEqual(plain.returncode, 0, plain.stderr)
        plain_data = json.loads(plain.stdout)
        self.assertNotIn("swarm_plan", plain_data)

        extended = cli(
            "decide",
            "--signals",
            '{"files": 5, "security": true}',
            "--with-swarm",
            "--quota-low",
        )
        self.assertEqual(extended.returncode, 0, extended.stderr)
        ext_data = json.loads(extended.stdout)
        self.assertIn("swarm_plan", ext_data)
        self.assertTrue(ext_data["swarm_plan"]["should_swarm"])
        self.assertTrue(ext_data["swarm_plan"]["quota_low"])
        self.assertEqual(ext_data["swarm_plan"]["role_profiles"]["verifier"]["model_tier"], "balanced")

    def test_cli_swarm_plan_signals_and_contract(self):
        res = cli("swarm-plan", "--signals", '{"independent_workstreams": 2, "files": 4}')
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["should_swarm"])
        self.assertEqual(data["recommended_command"], "/swarm")
        self.assertEqual(data["fallback_policy"]["inspect_models_action"], 'swarm{action:"models"}')

        with tempfile.TemporaryDirectory() as tmp:
            contract_file = Path(tmp) / "contract.json"
            contract_file.write_text(
                json.dumps({
                    "mode": "security-review",
                    "objective": "Audit auth flow",
                    "acceptance_criteria": [{"id": "AC-1"}, {"id": "AC-2"}, {"id": "AC-3"}],
                }),
                encoding="utf-8",
            )
            c_res = cli("swarm-plan", "--contract", str(contract_file), "--budget-profile", "team")
            self.assertEqual(c_res.returncode, 0, c_res.stderr)
            c_data = json.loads(c_res.stdout)
            self.assertTrue(c_data["should_swarm"])
            self.assertEqual(c_data["budget_profile"], "team")

    def test_cli_swarm_plan_rejects_bad_inputs(self):
        bad_json = cli("swarm-plan", "--signals", "{not-json")
        self.assertEqual(bad_json.returncode, 1)
        self.assertIn("error", json.loads(bad_json.stdout))

        non_obj = cli("swarm-plan", "--signals", "[1, 2]")
        self.assertEqual(non_obj.returncode, 1)
        self.assertIn("error", json.loads(non_obj.stdout))

        missing_contract = cli("swarm-plan", "--contract", "does-not-exist.json")
        self.assertEqual(missing_contract.returncode, 1)
        self.assertIn("error", json.loads(missing_contract.stdout))

    def test_cli_doctor_reports_swarm_planner(self):
        res = cli("doctor")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["swarm_planner"])
        self.assertTrue(data["components"]["swarm_planner"])


if __name__ == "__main__":
    unittest.main()
