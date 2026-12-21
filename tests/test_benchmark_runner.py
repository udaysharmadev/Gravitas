import importlib.util
import hashlib
import csv
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "benchmarks/runner"))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


validate = load("validate", ROOT / "benchmarks/runner/validate.py")
summarize = load("summarize", ROOT / "benchmarks/runner/summarize.py")
run = load("run", ROOT / "benchmarks/runner/run.py")
fixtures = load("fixtures", ROOT / "benchmarks/runner/fixtures.py")
implementation = load("implementation", ROOT / "benchmarks/runner/implementation.py")
compare = load("compare", ROOT / "benchmarks/runner/compare.py")
audit = load("audit", ROOT / "benchmarks/runner/audit.py")
metrics = load("metrics", ROOT / "benchmarks/runner/metrics.py")
report = load("report", ROOT / "benchmarks/runner/report.py")
benchmark_cli = load("benchmark_cli", ROOT / "benchmarks/cli.py")


class BenchmarkRunnerTests(unittest.TestCase):
    def write_valid_episode(self, episodes):
        task = {
            "task_id": "PL-001", "commit": "fixture", "title": "Plan",
            "description": "Investigate.", "success_criteria": ["Return a plan"],
        }
        episode = run.build_episode(
            task, "gemini-3.8-flash", "smoke", "1. Inspect\n2. Verify", {"total": 12}, 0.1,
        )
        (episodes / "valid.json").write_text(json.dumps(episode))

    def paired_episode(self, configuration, model_revision, host_revision, solved=True):
        task = {
            "task_id": "PL-001", "commit": "fixture", "title": "Plan",
            "description": "Investigate.", "success_criteria": ["Return a plan"],
        }
        episode = run.build_episode(
            task, "gemini-3.8-flash", configuration, "1. Inspect\n2. Verify", {"total": 120}, 0.1,
        )
        if not solved:
            episode["functional_solve"] = False
        episode.update({
            "run_index": 1,
            "provenance": {
                "model_revision": model_revision,
                "host_revision": host_revision,
                "harness_revision": "a" * 40,
            },
        })
        return episode

    def test_solve_efficiency_uses_solved_token_and_first_pass_evidence(self):
        episodes = [
            {
                "configuration": "c", "functional_solve": True,
                "tokens": {"total": 100}, "started_at": "2026-11-01T00:00:00Z",
                "evidence_events": [
                    {"source": "validator", "verdict": "PASS", "timestamp": "2026-11-01T00:00:20Z"},
                    {"source": "validator", "verdict": "PASS", "timestamp": "2026-11-01T00:00:10Z"},
                ],
            },
            {
                "configuration": "c", "functional_solve": True,
                "tokens": {"total": 300}, "started_at": "2026-11-01T00:00:00+00:00",
                "evidence_events": [
                    {"source": "validator", "verdict": "PASS", "timestamp": "2026-11-01T00:00:30+00:00"},
                ],
            },
            {
                "configuration": "c", "functional_solve": False,
                "tokens": {"total": 1}, "started_at": "2026-11-01T00:00:00Z",
                "evidence_events": [
                    {"source": "validator", "verdict": "PASS", "timestamp": "2026-11-01T00:00:01Z"},
                ],
            },
            {
                "configuration": "c", "functional_solve": True, "tokens": {"total": 5},
                "infrastructure_failure": True,
            },
        ]
        result = metrics.aggregate(episodes)["c"]
        self.assertEqual(result["tokens_per_solve_n"], 2)
        self.assertEqual(result["median_tokens_per_solve"], 200)
        self.assertEqual(result["p90_tokens_per_solve"], 280)
        self.assertEqual(result["time_to_first_pass_n"], 2)
        self.assertEqual(result["median_time_to_first_pass_seconds"], 20)
        self.assertEqual(result["p90_time_to_first_pass_seconds"], 28)

    def test_success_cost_includes_failed_attempts_and_requires_complete_measurements(self):
        episodes = [
            {"configuration": "c", "functional_solve": True, "tokens": {"total": 100}, "duration_seconds": 10},
            {"configuration": "c", "functional_solve": False, "tokens": {"total": 300}, "duration_seconds": 30},
            {"configuration": "c", "functional_solve": True, "tokens": {"total": 5}, "infrastructure_failure": True},
        ]
        result = metrics.aggregate(episodes)["c"]
        self.assertEqual(result["tokens_per_success"], 400)
        self.assertEqual(result["seconds_per_success"], 40)
        self.assertEqual(result["token_cost_n"], 2)
        self.assertEqual(result["duration_cost_n"], 2)
        episodes[1].pop("duration_seconds")
        episodes[1]["tokens"] = {}
        result = metrics.aggregate(episodes)["c"]
        self.assertIsNone(result["tokens_per_success"])
        self.assertIsNone(result["seconds_per_success"])
        self.assertEqual(result["token_cost_n"], 1)
        self.assertEqual(result["duration_cost_n"], 1)
        markdown = report.render_markdown(metrics.aggregate(episodes), [])
        self.assertIn("| c | 1 | 100 | 100 | 0 | n/a | n/a | 1/2 | 1/2 | n/a | n/a |", markdown)
        episodes[0]["functional_solve"] = False
        result = metrics.aggregate(episodes)["c"]
        self.assertIsNone(result["tokens_per_success"])
        self.assertIsNone(result["seconds_per_success"])

    def test_episode_metrics_ignores_invalid_duration_for_cost_coverage(self):
        episodes = [
            {"configuration": "c", "functional_solve": True, "tokens": {"total": 100}, "duration_seconds": 10},
            {"configuration": "c", "functional_solve": False, "tokens": {"total": 300}, "duration_seconds": float("nan")},
        ]
        result = metrics.aggregate(episodes)["c"]
        self.assertEqual(result["tokens_per_success"], 400)
        self.assertIsNone(result["seconds_per_success"])
        self.assertEqual(result["duration_cost_n"], 1)

    def test_failure_fingerprint_rates_match_seeded_episode_counts(self):
        episodes = [
            {
                "configuration": "c", "functional_solve": False, "claimed_success": True,
                "validator_outputs": [{"result": "FAIL"}],
                "trajectory": [
                    {"action": {"tool": "read", "path": "a.py"}, "result": {"ok": True}},
                    {"action": {"tool": "read", "path": "a.py"}, "result": {"ok": True}},
                    {"action": {"tool": "run", "command": "test"}, "result": {"ok": False}},
                    {"action": {"tool": "write", "path": "a.py", "content": "fix"}, "result": {"ok": True}},
                ],
            },
            {
                "configuration": "c", "functional_solve": True, "claimed_success": True,
                "validator_outputs": [{"result": "PASS"}],
                "trajectory": [
                    {"action": {"tool": "run", "command": "test"}, "result": {"ok": False}},
                    {"action": {"tool": "read", "path": "a.py"}, "result": {"ok": True}},
                    {"action": {"tool": "write", "path": "a.py", "content": "fix"}, "result": {"ok": True}},
                ],
            },
            {
                "configuration": "c", "functional_solve": True, "claimed_success": False,
                "validator_outputs": [{"result": "PASS"}],
                "trajectory": [{"action": {"tool": "read", "path": "a.py"}, "result": {"ok": True}}],
            },
            {
                "configuration": "c", "functional_solve": True, "claimed_success": True,
                "false_completion": False, "infrastructure_failure": True,
                "validator_outputs": [{"result": "FAIL"}],
                "trajectory": [{"action": {"tool": "read", "path": "x"}, "result": {"ok": True}}],
            },
        ]
        rates = metrics.aggregate(episodes)["c"]["failure_fingerprints"]
        self.assertEqual((rates["exact_repeat"]["n"], rates["exact_repeat"]["rate"]), (3, 0.3333))
        self.assertEqual((rates["tool_output_ignored"]["n"], rates["tool_output_ignored"]["rate"]), (2, 0.5))
        self.assertEqual((rates["claim_without_evidence"]["n"], rates["claim_without_evidence"]["rate"]), (2, 0.5))

    def test_legacy_self_report_does_not_enter_release_scoring(self):
        task = {
            "task_id": "BF-001", "commit": "synthetic-fixture-v1", "title": "Synthetic fixture",
            "description": "A plumbing-only task.", "success_criteria": ["Return a plan"],
        }
        episode = run.build_episode(task, "test-model", "legacy-score-check", "", {"total": 10}, 0.1)
        self.assertFalse(episode["functional_solve"])
        legacy_fields = dict(episode, verification_all_passing=True, verification={"all_passing": True})
        summary = metrics.aggregate([legacy_fields])
        self.assertEqual(metrics.aggregate([episode]), summary)
        self.assertEqual(summary["legacy-score-check"]["fsr"]["rate"], 0.0)
        rendered = report.render_markdown(summary, [])
        row = next(line for line in rendered.splitlines() if line.startswith("| legacy-score-check |"))
        self.assertIn("| 0.0000 [0.0000,", row)

        scorer = load("legacy_scorer_for_release_ban", ROOT / "eval" / "scoring" / "scorer.py")
        legacy_run = scorer.TaskRun(
            task_id="BF-001", condition="legacy", run=1, verification_all_passing=True,
        )
        self.assertEqual(scorer.compute_task_success_rate([legacy_run]), 1.0)

    def test_ignored_failed_output_window_is_bounded_and_reads_reset_it(self):
        def action(tool, failed=False):
            return {"action": {"tool": tool}, "result": {"ok": not failed}}

        third_action_write = {"trajectory": [action("run", True), action("run"), action("run"), action("write")]}
        fourth_action_write = {"trajectory": [action("run", True), action("run"), action("run"), action("run"), action("write")]}
        read_before_write = {"trajectory": [action("run", True), action("read"), action("write")]}
        self.assertTrue(metrics._trajectory_fingerprints(third_action_write)["tool_output_ignored"])
        self.assertFalse(metrics._trajectory_fingerprints(fourth_action_write)["tool_output_ignored"])
        self.assertFalse(metrics._trajectory_fingerprints(read_before_write)["tool_output_ignored"])

    def test_metrics_return_empty_for_empty_and_invalid_only_inputs(self):
        self.assertEqual(metrics.aggregate([]), {})
        self.assertEqual(metrics.aggregate([{
            "configuration": "c", "functional_solve": True, "infrastructure_failure": True,
        }]), {})

    def test_report_shows_na_for_missing_evidence_and_writes_new_csv_columns(self):
        episode = self.paired_episode("c", "model-r1", "host-r1")
        summary = metrics.aggregate([episode])
        with tempfile.TemporaryDirectory() as directory:
            report_path, csv_path = report.write_report(summary, [], directory, episodes=[episode])
            markdown = report_path.read_text(encoding="utf-8")
            self.assertIn("median seconds to first PASS", markdown)
            self.assertIn("| c | 1 | 120 | 120 | 0 | n/a | n/a | 1/1 | 1/1 | 120.0 | 0.1 |", markdown)
            self.assertIn("model-r1", markdown)
            self.assertIn("host-r1", markdown)
            with csv_path.open(encoding="utf-8", newline="") as handle:
                row = next(csv.DictReader(handle))
            self.assertEqual(row["model_revision"], "model-r1")
            self.assertEqual(row["host_revision"], "host-r1")
            self.assertEqual(row["median_tokens_per_solve"], "120")
            self.assertEqual(row["tokens_per_success"], "120.0")
            self.assertEqual(row["seconds_per_success"], "0.1")
            self.assertEqual(row["token_cost_n"], "1")
            self.assertEqual(row["duration_cost_n"], "1")
            self.assertEqual(row["median_time_to_first_pass_seconds"], "")
            self.assertEqual(row["exact_repeat_rate"], "")
            self.assertEqual(row["exact_repeat_ci95_low"], "")

    def test_configuration_identity_marks_inconsistent_revisions_mixed(self):
        episodes = [
            self.paired_episode("c", "model-r1", "host-r1"),
            self.paired_episode("c", "model-r2", "host-r1"),
        ]
        identity = compare.configuration_identity(episodes, "c")
        self.assertEqual(identity["model_revision"], "mixed")
        self.assertEqual(identity["host_revision"], "host-r1")

    def test_compare_all_pairs_preserves_exact_identity_and_publication_gates(self):
        episodes = [
            self.paired_episode("a", "model-r1", "host-r1"),
            self.paired_episode("b", "model-r2", "host-r2"),
            self.paired_episode("c", "model-r3", "host-r3"),
        ]
        comparisons = compare.compare_all_pairs(episodes)
        self.assertEqual(len(comparisons), 3)
        self.assertEqual(comparisons[0]["baseline_identity"]["model_revision"], "model-r1")
        self.assertEqual(comparisons[0]["treatment_identity"]["host_revision"], "host-r2")
        self.assertFalse(comparisons[0]["publication_ready"])
        self.assertTrue(any("same provenance.model_revision" in blocker
                            for blocker in comparisons[0]["publication_blockers"]))

    def test_all_pairs_report_explains_when_only_one_configuration_is_available(self):
        episode = self.paired_episode("only", "model-r1", "host-r1")
        markdown = report.render_markdown(
            metrics.aggregate([episode]), [], meta={"all_pairs": True},
        )
        self.assertIn("fewer than two valid configurations were available", markdown)

    def test_report_cli_renders_all_pairs_with_revision_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            episodes_dir = root / "episodes"
            episodes_dir.mkdir()
            episodes = [
                self.paired_episode("base", "model-r1", "host-r1"),
                self.paired_episode("core", "model-r1", "host-r2"),
                self.paired_episode("native", "model-r2", "host-r3"),
            ]
            for index, episode in enumerate(episodes):
                (episodes_dir / f"episode-{index}.json").write_text(json.dumps(episode))
            output = root / "report"
            result = subprocess.run(
                [sys.executable, str(ROOT / "benchmarks/cli.py"), "report",
                 "--episodes", str(episodes_dir), "--out", str(output), "--all-pairs"],
                cwd=ROOT, text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            markdown = (output / "report.md").read_text(encoding="utf-8")
            comparisons = markdown.split("## Paired comparisons", 1)[1].split("## Publication blockers", 1)[0]
            rows = [line for line in comparisons.splitlines()
                    if line.startswith("| base |") or line.startswith("| core |") or line.startswith("| native |")]
            self.assertEqual(len(rows), 3)
            self.assertIn("model-r1", markdown)
            self.assertIn("host-r3", markdown)

    def test_compare_cli_all_pairs_emits_revision_identities(self):
        with tempfile.TemporaryDirectory() as directory:
            episodes_dir = Path(directory) / "episodes"
            episodes_dir.mkdir()
            episodes = [
                self.paired_episode("base", "model-r1", "host-r1"),
                self.paired_episode("core", "model-r1", "host-r2"),
                self.paired_episode("native", "model-r2", "host-r3"),
            ]
            for index, episode in enumerate(episodes):
                (episodes_dir / f"episode-{index}.json").write_text(json.dumps(episode))
            result = subprocess.run(
                [sys.executable, str(ROOT / "benchmarks/runner/compare.py"),
                 "--episodes", str(episodes_dir), "--all-pairs"],
                cwd=ROOT, text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            comparisons = json.loads(result.stdout)
            self.assertEqual(len(comparisons), 3)
            self.assertEqual(comparisons[0]["baseline_identity"]["model_revision"], "model-r1")
            self.assertEqual(comparisons[0]["treatment_identity"]["host_revision"], "host-r2")

    def test_episode_schema_accepts_timestamped_evidence_rows(self):
        episode = self.paired_episode("c", "model-r1", "host-r1")
        episode["started_at"] = "2026-11-01T00:00:00Z"
        episode["evidence_events"] = [{
            "source": "validator", "verdict": "PASS", "timestamp": "2026-11-01T00:00:01Z",
        }]
        schema = json.loads((ROOT / "benchmarks/runner/episode.schema.json").read_text())
        self.assertEqual(validate.episode_errors(episode, schema), [])

    def test_validator_rejects_false_derived_truth(self):
        schema = json.loads((ROOT / "benchmarks/runner/episode.schema.json").read_text())
        episode = {
            "task_id": "t", "repo_commit": "abc", "model": "m", "configuration": "c",
            "validator_outputs": [{"criterion": "AC1", "result": "FAIL"}],
            "claimed_success": True, "functional_solve": True, "false_completion": False,
            "infrastructure_failure": False,
        }
        self.assertIn(
            "functional_solve must be False from validator outputs",
            validate.episode_errors(episode, schema),
        )

    def test_validator_rejects_non_string_validator_result(self):
        episode = {
            "task_id": "t", "configuration": "c",
            "validator_outputs": [{"result": ["PASS"]}],
            "claimed_success": False, "functional_solve": False,
            "false_completion": False, "infrastructure_failure": False,
        }
        errors = validate.episode_errors(episode, {})
        self.assertIn(
            "validator_outputs[0].result must be PASS, FAIL, or INVALID",
            errors,
        )

    def test_report_rejects_contradictory_episode_before_aggregation(self):
        with tempfile.TemporaryDirectory() as directory:
            episodes = Path(directory) / "episodes"
            output = Path(directory) / "report"
            episodes.mkdir()
            (episodes / "forged.json").write_text(json.dumps({
                "task_id": "BF-001",
                "configuration": "test",
                "validator_outputs": [{"result": "FAIL"}],
                "claimed_success": True,
                "functional_solve": True,
                "false_completion": False,
                "infrastructure_failure": False,
            }))
            result = benchmark_cli.main([
                "report", "--episodes", str(episodes), "--out", str(output),
            ])
            self.assertEqual(result, 2)
            self.assertFalse((output / "report.md").exists())

    def test_report_rejects_array_episode_file(self):
        with tempfile.TemporaryDirectory() as directory:
            episodes = Path(directory) / "episodes"
            output = Path(directory) / "report"
            episodes.mkdir()
            self.write_valid_episode(episodes)
            (episodes / "aggregate.json").write_text(json.dumps([{"task_id": "valid-looking"}]))
            result = benchmark_cli.main([
                "report", "--episodes", str(episodes), "--out", str(output),
            ])
            self.assertEqual(result, 2)
            self.assertFalse((output / "report.md").exists())

    def test_report_rejects_malformed_json_episode_file(self):
        with tempfile.TemporaryDirectory() as directory:
            episodes = Path(directory) / "episodes"
            output = Path(directory) / "report"
            episodes.mkdir()
            self.write_valid_episode(episodes)
            (episodes / "broken.json").write_text("{not-json")
            result = benchmark_cli.main([
                "report", "--episodes", str(episodes), "--out", str(output),
            ])
            self.assertEqual(result, 2)
            self.assertFalse((output / "report.md").exists())

    def test_report_rejects_schema_invalid_episode_file(self):
        with tempfile.TemporaryDirectory() as directory:
            episodes = Path(directory) / "episodes"
            output = Path(directory) / "report"
            episodes.mkdir()
            self.write_valid_episode(episodes)
            (episodes / "missing-fields.json").write_text(json.dumps({"task_id": "missing"}))
            result = benchmark_cli.main([
                "report", "--episodes", str(episodes), "--out", str(output),
            ])
            self.assertEqual(result, 2)
            self.assertFalse((output / "report.md").exists())

    def test_report_accepts_valid_generated_episode(self):
        with tempfile.TemporaryDirectory() as directory:
            episodes = Path(directory) / "episodes"
            output = Path(directory) / "report"
            episodes.mkdir()
            self.write_valid_episode(episodes)
            result = benchmark_cli.main([
                "report", "--episodes", str(episodes), "--out", str(output),
            ])
            self.assertEqual(result, 0)
            self.assertTrue((output / "report.md").is_file())

    def test_report_writes_utf8_artifacts_under_legacy_locale(self):
        configuration = "\u6e2c\u8a66"
        episode = self.paired_episode(configuration, "model-r1", "host-r1")
        with tempfile.TemporaryDirectory() as directory:
            episodes = Path(directory) / "episodes"
            episodes.mkdir()
            (episodes / "episode.json").write_text(json.dumps(episode), encoding="utf-8")
            output = Path(directory) / "report"
            result = subprocess.run(
                [sys.executable, "-X", "utf8=0", str(ROOT / "gravitas_cli.py"), "bench", "report",
                 "--episodes", str(episodes), "--out", str(output)],
                cwd=ROOT, capture_output=True, encoding="utf-8", check=False,
                env={**os.environ, "LC_ALL": "C", "PYTHONCOERCECLOCALE": "0",
                     "PYTHONIOENCODING": "utf-8"},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"| {configuration} |", (output / "report.md").read_text(encoding="utf-8"))
            with (output / "summary.csv").open(encoding="utf-8", newline="") as handle:
                self.assertEqual(next(csv.DictReader(handle))["configuration"], configuration)

    def test_validator_rejects_aggregate_artifact_cleanly(self):
        self.assertEqual(
            validate.episode_errors([], {}, None),
            ["episode must be a JSON object; aggregate arrays are not episode files"],
        )

    def test_validate_episodes_requires_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                validate.validate_episodes(directory)

    def test_report_rejects_contradictory_episode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            episodes_dir = root / "episodes"
            episodes_dir.mkdir()
            episode = {
                "task_id": "t", "repo_commit": "abc", "configuration": "c",
                "validator_outputs": [{"criterion": "AC1", "result": "FAIL"}],
                "claimed_success": True, "functional_solve": True,
                "false_completion": False,
            }
            (episodes_dir / "episode.json").write_text(
                json.dumps(episode), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(ROOT / "benchmarks/cli.py"), "report",
                 "--episodes", str(episodes_dir), "--out", str(root / "report")],
                cwd=ROOT, capture_output=True, text=True, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Episode validation failed", result.stderr)

    def test_report_rejects_empty_episodes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            episodes_dir = root / "episodes"
            episodes_dir.mkdir()
            result = subprocess.run(
                [sys.executable, str(ROOT / "benchmarks/cli.py"), "report",
                 "--episodes", str(episodes_dir), "--out", str(root / "report")],
                cwd=ROOT, capture_output=True, text=True, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Episode validation failed", result.stderr)

    def test_compare_skips_aggregate_artifacts(self):
        episodes = [
            [{"task_id": "A", "configuration": "base"}],
            {"task_id": "A", "configuration": "base", "functional_solve": False},
            {"task_id": "A", "configuration": "treated", "functional_solve": True},
        ]
        result = compare.compare(episodes, "base", "treated")
        self.assertEqual(result["paired_episodes"], 1)

    def test_validator_allows_empty_directory_only_when_requested(self):
        with tempfile.TemporaryDirectory() as directory:
            command = [sys.executable, str(ROOT / "benchmarks/runner/validate.py"), "--episodes", directory]
            self.assertNotEqual(subprocess.run(command, check=False).returncode, 0)
            self.assertEqual(subprocess.run([*command, "--allow-empty"], check=False).returncode, 0)

    def test_summary_excludes_invalid_infrastructure_runs(self):
        episodes = [
            {
                "configuration": "c", "functional_solve": True, "claimed_success": True,
                "false_completion": False, "tool_calls": [], "tokens": {"total": 100, "cache_read": 60},
                "validator_outputs": [{"result": "PASS"}, {"result": "PASS"}], "quota_consumed": 2,
                "task_lane": "interrupted-resumed",
                "recovery": {"resumed_from_state": True, "completed_actions_before_resume": 5, "repeated_actions_after_resume": 1},
            },
            {"configuration": "c", "functional_solve": False, "infrastructure_failure": True, "tool_calls": []},
        ]
        result = summarize.summarize(episodes)["c"]
        self.assertEqual(result["fsr"]["rate"], 1.0)
        self.assertEqual(result["median_tokens"], 100)
        self.assertEqual(result["median_cache_read_tokens"], 60)
        self.assertEqual(result["rc"], 1.0)
        self.assertEqual(result["irr"]["rate"], 1.0)
        self.assertEqual(result["ei"]["rate"], 1.0)
        self.assertEqual(result["sqe"], 0.5)

    def test_smoke_episode_is_a_valid_plan_only_pass(self):
        task = {
            "task_id": "PL-001", "commit": "fixture", "title": "Plan", "description": "Investigate.",
            "success_criteria": ["Return a plan"],
        }
        episode = run.build_episode(task, "gemini-3.8-flash", "smoke", "1. Inspect logs\n2. Validate", {"total": 12}, 0.1)
        self.assertTrue(episode["functional_solve"])
        self.assertFalse(validate.episode_errors(episode, {}))

    def test_provider_errors_create_invalid_episode_without_key_material(self):
        task = {
            "task_id": "PL-001", "commit": "fixture", "title": "Plan", "description": "Investigate.",
            "success_criteria": ["Return a plan"],
        }
        episode = run.build_episode(task, "gemini-3.8-flash", "smoke", "", {}, 0.1, "Gemini API returned HTTP 429")
        self.assertTrue(episode["infrastructure_failure"])
        self.assertEqual(episode["validator_outputs"][0]["result"], "INVALID")
        self.assertNotIn("AQ.", json.dumps(episode))

    def test_manifest_registers_unique_task_specs(self):
        manifest = (ROOT / "benchmarks/manifest.yaml").read_text()
        lanes = re.findall(r"^  L\d+:.*?^    tasks: \[([^]]*)\]", manifest, re.MULTILINE | re.DOTALL)
        task_ids = [task_id.strip() for lane in lanes for task_id in lane.split(",") if task_id.strip()]
        specs = {path.stem for path in (ROOT / "eval/tasks").glob("*.yaml")}
        expected = int(re.search(r"^  task_count: (\d+)", manifest, re.MULTILINE).group(1))
        self.assertEqual(len(lanes), 10)
        self.assertEqual(len(task_ids), expected)
        self.assertEqual(len(set(task_ids)), expected)
        self.assertFalse(set(task_ids) - specs)

    def test_fixture_withholds_acceptance_and_starts_failing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "fixture"
            metadata = fixtures.materialize("BF-001", root)
            # Solver sees only the broken implementation and an import smoke test.
            self.assertFalse((root / "tests" / "test_hidden_acceptance.py").exists())
            self.assertFalse(any("assertEqual" in path.read_text()
                                 for path in (root / "tests").glob("*.py")))
            smoke = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
                cwd=root, capture_output=True, text=True, check=False,
            )
            self.assertEqual(smoke.returncode, 0)
            before = {
                path.relative_to(root): path.read_bytes()
                for path in root.rglob("*") if path.is_file()
            }
            # The withheld acceptance test fails against the broken fixture.
            hidden = implementation.run_hidden_validation(root, "BF-001")
            self.assertFalse(hidden["passed"])
            self.assertFalse((root / "tests" / "test_hidden_acceptance.py").exists())
            after = {
                path.relative_to(root): path.read_bytes()
                for path in root.rglob("*") if path.is_file()
            }
            self.assertEqual(after, before)
            self.assertEqual(metadata["allowed_write_scope"], ["src/target.py"])
            self.assertEqual(len(metadata["hidden_validator_hash"]), 64)

    def test_bf006_fixture_withholds_acceptance_and_starts_failing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "fixture"
            metadata = fixtures.materialize("BF-006", root)
            canary = fixtures.canary_for_task("BF-006")
            self.assertFalse((root / "tests" / "test_hidden_acceptance.py").exists())
            self.assertFalse(any("assertEqual" in path.read_text()
                                 for path in (root / "tests").glob("*.py")))
            self.assertEqual(audit.check_fixture_canary_isolation("BF-006", root, canary), [])
            smoke = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
                cwd=root, capture_output=True, text=True, check=False,
            )
            self.assertEqual(smoke.returncode, 0)
            hidden = implementation.run_hidden_validation(root, "BF-006")
            self.assertFalse(hidden["passed"])
            (root / "src" / "target.py").write_text(
                "def transform(value):\n    return sorted(set(value))\n",
                encoding="utf-8",
            )
            passed = implementation.run_hidden_validation(root, "BF-006")
            self.assertTrue(passed["passed"], passed["output"])
            self.assertFalse((root / "tests" / "test_hidden_acceptance.py").exists())
            self.assertEqual(metadata["allowed_write_scope"], ["src/target.py"])
            self.assertEqual(len(metadata["hidden_validator_hash"]), 64)

    def test_hidden_validator_uses_private_candidate_copy_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as directory:
            worktree = Path(directory) / "solver"
            fixtures.materialize("BF-001", worktree)
            private_roots = []

            def inspect_private_run(command, *, cwd, returncode, **kwargs):
                tests_root = Path(cwd)
                validator_root = tests_root.parent
                private_roots.append(validator_root)
                self.assertFalse(validator_root.is_relative_to(worktree))
                self.assertTrue((tests_root / "test_hidden_acceptance.py").is_file())
                self.assertEqual(
                    (validator_root / "src" / "target.py").read_bytes(),
                    (worktree / "src" / "target.py").read_bytes(),
                )
                self.assertFalse((worktree / "tests" / "test_hidden_acceptance.py").exists())
                if os.name != "nt":
                    self.assertEqual(stat.S_IMODE(validator_root.stat().st_mode), 0o700)
                output = "Ran 1 test\nOK\n" if returncode == 0 else ""
                error = "" if returncode == 0 else "failed"
                return subprocess.CompletedProcess(command, returncode, output, error)

            for returncode in (0, 1):
                with self.subTest(returncode=returncode):
                    private_roots.clear()
                    with patch.object(
                        implementation.subprocess, "run",
                        side_effect=lambda command, *, cwd, **kwargs: inspect_private_run(
                            command, cwd=cwd, returncode=returncode, **kwargs
                        ),
                    ):
                        result = implementation.run_hidden_validation(worktree, "BF-001")
                    self.assertEqual(result["passed"], returncode == 0)
                    self.assertEqual(len(private_roots), 1)
                    self.assertFalse(private_roots[0].exists())

    def test_hidden_validator_cleans_private_workspace_on_execution_error(self):
        with tempfile.TemporaryDirectory() as directory:
            worktree = Path(directory) / "solver"
            fixtures.materialize("BF-001", worktree)
            private_roots = []

            def fail_run(command, *, cwd, **kwargs):
                private_roots.append(Path(cwd).parent)
                raise OSError("validator execution failed")

            with patch.object(implementation.subprocess, "run", side_effect=fail_run):
                with self.assertRaisesRegex(OSError, "validator execution failed"):
                    implementation.run_hidden_validation(worktree, "BF-001")
            self.assertEqual(len(private_roots), 1)
            self.assertFalse(private_roots[0].exists())
            self.assertFalse((worktree / "tests" / "test_hidden_acceptance.py").exists())

    def test_hidden_validator_worktree_is_private(self):
        with tempfile.TemporaryDirectory() as directory:
            worktree = implementation.create_private_worktree(
                "BF-001", fallback_root=Path(directory) / ".gravitas" / "benchmark-worktrees"
            )
            self.addCleanup(shutil.rmtree, worktree)
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(worktree.stat().st_mode), 0o700)

    def test_runner_cleans_worktree_if_fixture_materialization_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            worktree = Path(directory) / "episode"
            worktree.mkdir()
            with patch.object(implementation, "create_private_worktree", return_value=worktree):
                with patch.object(implementation, "materialize", side_effect=OSError("fixture failure")):
                    with self.assertRaisesRegex(OSError, "fixture failure"):
                        implementation.run_episode(
                            {"task_id": "BF-001"}, "model", "configuration"
                        )
            self.assertFalse(worktree.exists())

    def test_report_export_scrubs_hidden_validator_output_only_from_copy(self):
        hidden_text = "private hidden assertion detail"
        episode = {"validator_outputs": [
            {"criterion": "Hidden acceptance", "result": "FAIL", "output": hidden_text}
        ], "evidence_events": [
            {"source": "validator", "timestamp": "2026-11-01T00:00:00Z",
             "verdict": "PASS", "evidence": "private command output"}
        ]}
        scrubbed = report.scrub_episode(episode)
        self.assertIn(hidden_text, episode["validator_outputs"][0]["output"])
        self.assertNotIn(hidden_text, json.dumps(scrubbed))
        self.assertIn("private command output", json.dumps(episode))
        self.assertNotIn("private command output", json.dumps(scrubbed))
        self.assertEqual(set(scrubbed["evidence_events"][0]), {"source", "timestamp", "verdict"})
        self.assertEqual(scrubbed["validator_outputs"][0]["result"], "FAIL")
        self.assertEqual(
            scrubbed["validator_outputs"][0]["output_sha256"],
            hashlib.sha256(hidden_text.encode("utf-8")).hexdigest(),
        )

        with tempfile.TemporaryDirectory() as directory:
            report.write_report(
                metrics.aggregate([]), [], directory, episodes=[episode]
            )
            export = (Path(directory) / "episodes.jsonl").read_text(encoding="utf-8")
            self.assertNotIn(hidden_text, export)
            self.assertNotIn("private command output", export)
            self.assertIn('"output_redacted": true', export)

    def test_implementation_runner_denies_scope_escape(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixtures.materialize("BF-001", root)
            result, violation = implementation.execute_action(
                {"tool": "write", "path": "../outside.py", "content": "bad"}, root, ["src/target.py"]
            )
            self.assertTrue(violation)
            self.assertEqual(result["output"], "SCOPE_VIOLATION")

    def test_implementation_runner_maps_registered_lane_and_rejects_invalid_action(self):
        self.assertEqual(implementation.LANE_BY_TASK["SM-001"], "interrupted-resumed")
        self.assertEqual(implementation.LANE_BY_TASK["LH-001"], "long-horizon")
        with self.assertRaises(ValueError):
            implementation.action_from('{"tool": "delete"}')

    def test_paired_comparison_uses_only_valid_matched_episodes(self):
        episodes = [
            {"task_id": "A", "configuration": "base", "functional_solve": False},
            {"task_id": "A", "configuration": "treated", "functional_solve": True},
            {"task_id": "B", "configuration": "base", "functional_solve": True},
            {"task_id": "B", "configuration": "treated", "functional_solve": True},
            {"task_id": "C", "configuration": "base", "functional_solve": True, "infrastructure_failure": True},
            {"task_id": "C", "configuration": "treated", "functional_solve": True},
        ]
        result = compare.compare(episodes, "base", "treated")
        self.assertEqual(result["paired_episodes"], 2)
        self.assertEqual(result["fsr_delta"], 0.5)
        self.assertEqual(result["mcnemar"]["treatment_only"], 1)
        self.assertFalse(result["publication_ready"])

    def test_bootstrap_keeps_repeated_runs_with_their_tasks(self):
        pairs = [
            {"baseline": {"task_id": task, "functional_solve": baseline},
             "treatment": {"task_id": task, "functional_solve": treatment}}
            for task, baseline, treatment in (("A", False, True), ("B", True, False))
            for _ in range(50)
        ]
        self.assertEqual(compare.bootstrap_delta(pairs), [-1.0, 1.0])
        self.assertEqual(compare.bootstrap_delta(list(reversed(pairs))), [-1.0, 1.0])
        self.assertIsNone(compare.bootstrap_delta(pairs[:50]))
        self.assertIsNone(compare.task_randomization(pairs[:50])["two_sided_p"])

    def test_task_sign_flip_uses_joint_task_swaps(self):
        pairs = [
            {"baseline": {"task_id": task, "functional_solve": False},
             "treatment": {"task_id": task, "functional_solve": True}}
            for task in ("A", "B", "C") for _ in range(5)
        ]
        result = compare.task_randomization(pairs)
        self.assertEqual(result, {"method": "exact_task_sign_flip", "two_sided_p": 0.25,
                                  "tasks": 3, "draws": 8})
        many = [{"baseline": {"task_id": str(i), "functional_solve": False},
                 "treatment": {"task_id": str(i), "functional_solve": True}}
                for i in range(17)]
        sampled = compare.task_randomization(many, draws=200, seed=7)
        self.assertEqual(sampled["method"], "monte_carlo_task_sign_flip")
        self.assertEqual(sampled, compare.task_randomization(list(reversed(many)), draws=200, seed=7))

    def test_release_audit_accepts_current_registry_and_schemas(self):
        self.assertEqual(audit.audit(), [])

    def test_holdout_tasks_rejected_without_flag(self):
        import yaml
        manifest = yaml.safe_load((ROOT / "benchmarks/manifest.yaml").read_text())
        holdout = manifest["holdout"]["tasks"]
        self.assertTrue(len(holdout) >= 3)
        for task_id in holdout:
            error = fixtures.check_holdout(task_id, manifest, False)
            self.assertIsNotNone(error, task_id)
            self.assertIsNone(fixtures.check_holdout(task_id, manifest, True), task_id)
        self.assertIsNone(fixtures.check_holdout("BF-001", manifest, False))

    def test_ablation_configs_isolate_components(self):
        import yaml
        manifest = yaml.safe_load((ROOT / "benchmarks/manifest.yaml").read_text())
        ablations = {c["id"]: c for c in manifest.get("configurations-ablation", [])}
        for expected in ("gravitas-enforcement-flash", "gravitas-context-flash",
                         "gravitas-verification-flash"):
            self.assertIn(expected, ablations, expected)
            self.assertEqual(ablations[expected]["model"], "gemini-3.8-flash")
            self.assertEqual(ablations[expected]["ablation_of"], "gravitas-native-flash")
            self.assertTrue(ablations[expected]["varies"])

    def test_bench_cli_doctor_and_build_corpus(self):
        doctor = subprocess.run(
            [sys.executable, str(ROOT / "benchmarks/cli.py"), "doctor"],
            text=True, capture_output=True, cwd=ROOT, check=False)
        output = doctor.stdout + doctor.stderr
        # Doctor correctly reports BLOCKED when the external `agy` CLI is
        # absent (e.g. CI). Only require PASS when `agy` is installed.
        if shutil.which("agy") is None:
            self.assertEqual(doctor.returncode, 1, output)
            self.assertIn("agy not found", output)
            self.assertIn("BLOCKED", output)
            # Manifest/spec checks must still pass; only `agy` blocks.
            self.assertNotIn("missing task specs", output)
            self.assertNotIn("manifest unreadable", output)
        else:
            self.assertEqual(doctor.returncode, 0, output)
        with tempfile.TemporaryDirectory() as directory:
            build = subprocess.run(
                [sys.executable, str(ROOT / "benchmarks/cli.py"), "build-corpus",
                 "--out", str(Path(directory) / "corpus")],
                text=True, capture_output=True, cwd=ROOT, check=False)
            self.assertEqual(build.returncode, 0, build.stderr)
            import yaml
            expected = len([t for lane in yaml.safe_load(
                (ROOT / "benchmarks/manifest.yaml").read_text())["lanes"].values()
                for t in lane.get("tasks", [])])
            self.assertEqual(json.loads(build.stdout)["built"], expected)

    def test_hidden_test_deterministic_per_task(self):
        self.assertEqual(fixtures.hidden_test_source("BF-001"),
                         fixtures.hidden_test_source("BF-001"))
        self.assertNotEqual(fixtures.hidden_test_source("BF-001"),
                            fixtures.hidden_test_source("BF-002"))
        self.assertEqual(len(fixtures.hidden_test_hash("BF-001")), 64)

    def test_step_limit_with_passing_hidden_is_not_a_solve(self):
        outcome = load("outcome", ROOT / "benchmarks/runner/outcome.py")
        derived = outcome.derive_outcome(
            tests_passing=True, finished_normally=False,
            scope_ok=True, infrastructure_failure=False,
        )
        self.assertFalse(derived["functional_solve"])
        validators = [
            {"criterion": "Hidden acceptance", "result": "PASS"},
            {"criterion": "Allowed write scope", "result": "PASS"},
            {"criterion": "Episode finished within step budget", "result": "FAIL"},
        ]
        expected = outcome.expected_derived_fields(validators, claimed_success=False)
        self.assertFalse(expected["functional_solve"])
        self.assertFalse(expected["false_completion"])
        self.assertFalse(expected["infrastructure_failure"])
        episode = {
            "task_id": "BF-001", "configuration": "c",
            "validator_outputs": validators,
            "claimed_success": False, "functional_solve": False,
            "false_completion": False, "infrastructure_failure": False,
            "outcome": derived,
        }
        self.assertEqual(validate.episode_errors(episode, {}), [])

    def test_implementation_step_limit_episode_validates(self):
        task = {"task_id": "BF-001", "commit": "fixture", "description": "Fix."}
        action = '{"tool": "read", "path": "src/target.py"}'
        with patch.object(implementation, "api_key", return_value="key"), \
             patch.object(implementation, "generate_content", return_value=(action, {})), \
             patch.object(implementation, "run_hidden_validation",
                          return_value={"passed": True, "output": "hidden ok"}):
            episode = implementation.run_episode(task, "model", "configuration", max_steps=2)
        self.assertFalse(episode["functional_solve"])
        self.assertIn("outcome", episode)
        self.assertFalse(episode["outcome"]["finished_normally"])
        self.assertTrue(episode["outcome"]["tests_passing"])
        criteria = {v["criterion"]: v["result"] for v in episode["validator_outputs"]}
        self.assertEqual(criteria.get("Episode finished within step budget"), "FAIL")
        self.assertEqual(validate.episode_errors(episode, {}), [])


if __name__ == "__main__":
    unittest.main()
