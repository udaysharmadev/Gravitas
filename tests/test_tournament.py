"""Tests for opt-in bounded patch tournament (#67)."""
import importlib.util
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft7Validator

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "benchmarks/runner") not in sys.path:
    sys.path.insert(0, str(ROOT / "benchmarks/runner"))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


import fixtures
import implementation
import report
import tournament
import validate

benchmark_cli = _load("benchmark_cli", ROOT / "benchmarks/cli.py")


class TournamentSelectionTests(unittest.TestCase):
    def test_select_winner_rejects_mismatched_validator_hash(self):
        candidates = [
            {
                "candidate_index": 0,
                "hidden_passed": True,
                "scope_violation": False,
                "fresh_owned_evidence": True,
                "contract_bound_command": True,
                "diff_lines": 2,
                "total_tokens": 100,
                "hidden_validator_hash": "a" * 64,
            },
            {
                "candidate_index": 1,
                "hidden_passed": True,
                "scope_violation": False,
                "fresh_owned_evidence": True,
                "contract_bound_command": True,
                "diff_lines": 1,
                "total_tokens": 50,
                "hidden_validator_hash": "b" * 64,
            },
        ]
        with self.assertRaisesRegex(ValueError, "hidden_validator_hash mismatch"):
            tournament.select_winner(candidates, "a" * 64)

    def test_selection_rule_order_and_forced_tie_break(self):
        expected_hash = "c" * 64
        base = {
            "hidden_passed": True,
            "scope_violation": False,
            "fresh_owned_evidence": True,
            "contract_bound_command": True,
            "diff_lines": 4,
            "total_tokens": 200,
            "hidden_validator_hash": expected_hash,
        }
        # Anti-majority-vote: two identical failing candidates cannot beat one passing candidate.
        failing_a = {**base, "candidate_index": 0, "hidden_passed": False, "diff_lines": 1, "total_tokens": 10}
        failing_b = {**base, "candidate_index": 1, "hidden_passed": False, "diff_lines": 1, "total_tokens": 10}
        passing_c = {**base, "candidate_index": 2, "diff_lines": 6, "total_tokens": 300}
        self.assertEqual(tournament.select_winner([failing_a, failing_b, passing_c], expected_hash)["candidate_index"], 2)

        # Scope violation loses even if diff/tokens are smaller.
        scoped = {**base, "candidate_index": 0, "diff_lines": 5}
        unscoped = {**base, "candidate_index": 1, "scope_violation": True, "diff_lines": 1, "total_tokens": 50}
        self.assertEqual(tournament.select_winner([unscoped, scoped], expected_hash)["candidate_index"], 0)

        # Smaller diff beats larger diff; fewer tokens breaks diff ties; lower index breaks exact ties.
        small_diff = {**base, "candidate_index": 1, "diff_lines": 2, "total_tokens": 500}
        large_diff = {**base, "candidate_index": 0, "diff_lines": 3, "total_tokens": 100}
        self.assertEqual(tournament.select_winner([large_diff, small_diff], expected_hash)["candidate_index"], 1)

        fewer_tokens = {**base, "candidate_index": 1, "diff_lines": 2, "total_tokens": 90}
        more_tokens = {**base, "candidate_index": 0, "diff_lines": 2, "total_tokens": 120}
        self.assertEqual(tournament.select_winner([more_tokens, fewer_tokens], expected_hash)["candidate_index"], 1)

        tie_a = {**base, "candidate_index": 0, "diff_lines": 2, "total_tokens": 100}
        tie_b = {**base, "candidate_index": 1, "diff_lines": 2, "total_tokens": 100}
        self.assertEqual(tournament.select_winner([tie_b, tie_a], expected_hash)["candidate_index"], 0)

    def test_full_validator_success_and_usable_candidates_beat_size(self):
        expected_hash = "d" * 64
        base = {
            "hidden_validator_hash": expected_hash,
            "hidden_passed": True,
            "scope_violation": False,
            "fresh_owned_evidence": True,
            "contract_bound_command": True,
            "diff_lines": 0,
            "total_tokens": 1,
            "infrastructure_failure": False,
        }
        incomplete = {**base, "candidate_index": 0, "functional_solve": False}
        complete = {**base, "candidate_index": 1, "functional_solve": True, "diff_lines": 20}
        self.assertEqual(
            tournament.select_winner([incomplete, complete], expected_hash)["candidate_index"],
            1,
        )

        failed_request = {
            **base, "candidate_index": 0, "functional_solve": False,
            "hidden_passed": False, "infrastructure_failure": True,
        }
        usable = {
            **base, "candidate_index": 1, "functional_solve": False,
            "hidden_passed": False, "infrastructure_failure": False,
        }
        self.assertEqual(
            tournament.select_winner([failed_request, usable], expected_hash)["candidate_index"],
            1,
        )
        self.assertIsNone(
            tournament.select_winner(
                [{**failed_request, "candidate_index": 0}, {**failed_request, "candidate_index": 1}],
                expected_hash,
            )
        )

    def test_package_import_works_without_runner_on_sys_path(self):
        result = subprocess.run(
            [sys.executable, "-c", "import benchmarks.runner.tournament"],
            cwd=ROOT,
            env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_bounds_reject_invalid_candidate_counts(self):
        task = {"task_id": "BF-001", "commit": "synthetic-fixture-v1", "description": "Fix."}
        for bad in (0, 1, tournament.MAX_TOURNAMENT_CANDIDATES + 1, True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                tournament.run_tournament_episode(task, "model", "config", candidates=bad)


class TournamentEndToEndTests(unittest.TestCase):
    def test_tournament_runs_identical_checks_accounts_cost_and_picks_minimal_passing_patch(self):
        # BF-001 maps to the "deduplicate" fixture: transform(['b', 'a', 'b']) == ['a', 'b']
        task = {"task_id": "BF-001", "commit": "synthetic-fixture-v1", "description": "Fix deduplicate."}
        schema = json.loads((ROOT / "benchmarks/runner/episode.schema.json").read_text(encoding="utf-8"))

        cand0_actions = [
            (json.dumps({"tool": "write", "path": "src/target.py", "content": "def transform(value):\n    return value\n"}), {"input": 10, "output": 10, "total": 20}),
            (json.dumps({"tool": "finish", "summary": "left unchanged"}), {"input": 5, "output": 5, "total": 10}),
        ]
        cand1_actions = [
            (json.dumps({"tool": "write", "path": "src/target.py", "content": "def transform(value):\n    # verbose fix\n    seen = set()\n    for item in value:\n        seen.add(item)\n    return sorted(seen)\n"}), {"input": 30, "output": 40, "total": 70}),
            (json.dumps({"tool": "finish", "summary": "verbose pass"}), {"input": 10, "output": 10, "total": 20}),
        ]
        cand2_actions = [
            (json.dumps({"tool": "write", "path": "src/target.py", "content": "def transform(value):\n    return sorted(set(value))\n"}), {"input": 15, "output": 15, "total": 30}),
            (json.dumps({"tool": "finish", "summary": "minimal pass"}), {"input": 5, "output": 5, "total": 10}),
        ]
        scripted = iter(cand0_actions + cand1_actions + cand2_actions)

        with patch.object(implementation, "api_key", return_value="key"), \
             patch.object(implementation, "generate_content", side_effect=lambda *args, **kwargs: next(scripted)):
            episode = tournament.run_tournament_episode(task, "gemini-3.8-flash", "tourney-test", candidates=3)

        self.assertTrue(episode["functional_solve"])
        self.assertEqual(episode["tournament"]["selected_index"], 2)
        self.assertEqual(episode["tournament"]["valid_candidates"], 3)
        self.assertEqual(episode["tournament"]["invalid_candidates"], 0)
        self.assertEqual(episode["hidden_validator_hash"], fixtures.hidden_test_hash("BF-001"))
        # Total tokens must sum across all 3 candidates (30 + 90 + 40 = 160).
        self.assertEqual(episode["tokens"]["total"], 160)
        self.assertEqual(
            episode["tournament"]["candidates"][2]["trajectory"],
            episode["trajectory"],
        )
        self.assertEqual(validate.episode_errors(episode, schema, Draft7Validator), [])
        scrubbed = report.scrub_episode(episode)
        self.assertNotIn("AssertionError", json.dumps(scrubbed))

    def test_invalid_candidate_is_tracked_separately_and_all_invalid_fails_cleanly(self):
        task = {"task_id": "BF-001", "commit": "synthetic-fixture-v1", "description": "Fix slug."}
        schema = json.loads((ROOT / "benchmarks/runner/episode.schema.json").read_text(encoding="utf-8"))

        calls = {"n": 0}

        def flaky_generate(*_args, **_kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise implementation.GeminiRequestError("HTTP 429")
            if calls["n"] == 2:
                return json.dumps({"tool": "write", "path": "src/target.py", "content": "def transform(value):\n    return sorted(set(value))\n"}), {"total": 25}
            return json.dumps({"tool": "finish", "summary": "fixed"}), {"total": 10}

        with patch.object(implementation, "api_key", return_value="key"), \
             patch.object(implementation, "generate_content", side_effect=flaky_generate):
            mixed = tournament.run_tournament_episode(task, "gemini-3.8-flash", "tourney-mixed", candidates=2)

        self.assertTrue(mixed["functional_solve"])
        self.assertEqual(mixed["tournament"]["valid_candidates"], 1)
        self.assertEqual(mixed["tournament"]["invalid_candidates"], 1)
        self.assertEqual(mixed["tournament"]["selected_index"], 1)
        self.assertEqual(validate.episode_errors(mixed, schema, Draft7Validator), [])

        with patch.object(implementation, "api_key", return_value="key"), \
             patch.object(implementation, "generate_content", side_effect=implementation.GeminiRequestError("HTTP 503")):
            all_invalid = tournament.run_tournament_episode(task, "gemini-3.8-flash", "tourney-invalid", candidates=2)

        self.assertFalse(all_invalid["functional_solve"])
        self.assertTrue(all_invalid["infrastructure_failure"])
        self.assertEqual(all_invalid["tournament"]["valid_candidates"], 0)
        self.assertEqual(all_invalid["tournament"]["invalid_candidates"], 2)
        self.assertIsNone(all_invalid["tournament"]["selected_index"])
        self.assertEqual(all_invalid["tournament"]["selection_status"], "no_usable_candidate")
        self.assertEqual(validate.episode_errors(all_invalid, schema, Draft7Validator), [])

    def test_cli_run_gates_tournament_behind_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_default = Path(tmp) / "default.json"
            out_tourney = Path(tmp) / "tourney.json"
            fake_ep = {"functional_solve": False, "infrastructure_failure": False}
            with patch.object(benchmark_cli, "Path", Path):
                with patch("implementation.run_episode", return_value=fake_ep) as single_mock, \
                     patch("tournament.run_tournament_episode", return_value=fake_ep) as tourney_mock, \
                     patch("run.result_path", side_effect=[out_default, out_tourney]):
                    rc1 = benchmark_cli.main([
                        "run", "--task-file", str(ROOT / "eval/tasks/BF-001.yaml"),
                        "--output", str(out_default),
                    ])
                    rc2 = benchmark_cli.main([
                        "run", "--task-file", str(ROOT / "eval/tasks/BF-001.yaml"),
                        "--tournament-candidates", "3",
                        "--output", str(out_tourney),
                    ])
            self.assertEqual(rc1, 0)
            self.assertEqual(rc2, 0)
            single_mock.assert_called_once()
            tourney_mock.assert_called_once()

        for bad_count in ("0", "6"):
            with self.subTest(bad_count=bad_count), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                benchmark_cli.main([
                    "run", "--task-file", str(ROOT / "eval/tasks/BF-001.yaml"),
                    "--tournament-candidates", bad_count,
                    "--output", str(out_tourney),
                ])

        with patch.object(sys, "argv", [
            "implementation", "--task-file", "ignored.yaml", "--output", "ignored.json",
            "--tournament-candidates", "6",
        ]), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            implementation.main()


if __name__ == "__main__":
    unittest.main()

