"""Regression coverage for the diagnostic-only trace linter."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / "plugins/gravitas-antigravity/scripts"
sys.path.insert(0, str(SCRIPTS))

from evidence_chain import append_evidence
from gravitas_trace import lint_trace


class TraceLinterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.session = self.root / ".gravitas/sessions/task"
        self.session.mkdir(parents=True)
        (self.session / "evidence.jsonl").write_text("")
        (self.session / "failures.jsonl").write_text("")
        self.home = self.root / "home"
        self.home.mkdir()

    def append_evidence(self, entry):
        with patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)}):
            append_evidence(self.session, entry)

    def append_validator_evidence(self):
        self.append_evidence({
            "source": "validator",
            "validator_id": "unit",
            "criterion_ids": ["AC1"],
            "command": ["python3", "-c", "pass"],
            "command_sha256": "0" * 64,
            "contract_sha256": "0" * 64,
            "contract_changed": False,
            "validation_start_head": None,
            "working_directory": str(self.root),
            "exit_code": 0,
            "stdout_sha256": "0" * 64,
            "stderr_sha256": "0" * 64,
            "working_tree_sha256": None,
            "git_snapshot_status": "not_git",
            "source_snapshot_changed": None,
            "source_snapshot_incomplete": False,
            "duration_ms": 0,
            "timed_out": False,
            "leftover_processes": False,
            "evidence": "validator unit exited 0",
            "verdict": "PASS",
        })

    def lint(self, **kwargs):
        with patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)}):
            return lint_trace(self.session, **kwargs)

    def test_repeated_failures_have_exact_remediation_without_raw_data(self):
        shutil.copyfile(ROOT / "tests/fixtures/traces/repeat-failure.jsonl",
                        self.session / "failures.jsonl")

        result = self.lint()
        encoded = json.dumps(result)
        finding = next(item for item in result["findings"]
                       if item["pattern"] == "repeated_failed_action")
        self.assertEqual(finding["repeated_fingerprints"], 1)
        self.assertEqual(finding["max_attempts"], 3)
        self.assertEqual(
            finding["remediation"],
            "Stop repeating this identical failed action. Re-read its target and the latest failure, "
            "change the diagnosis or strategy, and retry only when new evidence supports it.",
        )
        self.assertFalse(result["evidence_chain"]["anchored"])
        self.assertNotIn("sk-test-fake-1234567890abcdef", encoded)
        self.assertNotIn("pytest tests/test_auth.py", encoded)

    def test_anchored_resolution_resets_repeated_failure_count(self):
        fingerprint = "a1b2c3d4e5f60718"
        failures = [json.loads(line) for line in
                    (ROOT / "tests/fixtures/traces/repeat-failure.jsonl").read_text().splitlines()]
        marker = {
            "source": "failure_resolution",
            "fingerprint": fingerprint,
            "resolution_id": "resolution-1",
            "required_reads": ["src/auth.py"],
            "criterion_ids": [],
            "reason": "transient runner issue resolved",
            "timestamp": "2026-12-01T00:00:00+00:00",
        }
        self.append_evidence(marker)
        failures.append({key: marker[key] for key in (
            "fingerprint", "resolution_id", "required_reads", "criterion_ids", "reason", "timestamp"
        )} | {"resolved": True})
        failures.append({"tool": "run_command", "fingerprint": fingerprint, "error": "new failure"})
        (self.session / "failures.jsonl").write_text("".join(json.dumps(row) + "\n" for row in failures))

        result = self.lint()
        self.assertNotIn("repeated_failed_action", {item["pattern"] for item in result["findings"]})
        self.assertTrue(result["evidence_chain"]["anchored"])

    def test_unanchored_resolution_cannot_clear_repeated_failure(self):
        shutil.copyfile(ROOT / "tests/fixtures/traces/repeat-failure.jsonl",
                        self.session / "failures.jsonl")
        with (self.session / "failures.jsonl").open("a") as handle:
            handle.write(json.dumps({
                "fingerprint": "a1b2c3d4e5f60718", "resolved": True,
                "resolution_id": "forged", "reason": "",
                "timestamp": "2026-12-01T00:00:00+00:00",
                "required_reads": [], "criterion_ids": [],
            }) + "\n")

        result = self.lint()
        self.assertIn("repeated_failed_action", {item["pattern"] for item in result["findings"]})
        self.assertTrue(any("resolution markers were ignored" in item for item in result["limitations"]))

    def test_unchanged_hashed_reads_are_reported_without_file_paths(self):
        target = "/private/project/secret-name.py"
        same_hash = "a" * 64
        for _ in range(4):
            self.append_evidence({"source": "read", "file": target, "file_sha256": same_hash})

        result = self.lint()
        finding = next(item for item in result["findings"]
                       if item["pattern"] == "unchanged_repeated_reads")
        self.assertEqual(finding["duplicate_reads"], 3)
        self.assertEqual(finding["duplicate_ratio"], 0.75)
        self.assertEqual(
            finding["remediation"],
            "Repeated successful reads returned unchanged content without an intervening write. "
            "Stop rereading those files; use new evidence or run a focused validator.",
        )
        self.assertNotIn(target, json.dumps(result))
        self.assertEqual(finding["confidence"], "diagnostic_only")

    def test_write_resets_read_repeat_window(self):
        target = "/private/project/secret-name.py"
        self.append_evidence({"source": "read", "file": target, "file_sha256": "a" * 64})
        self.append_evidence({"source": "read", "file": target, "file_sha256": "a" * 64})
        self.append_evidence({"source": "write", "file": target})
        self.append_evidence({"source": "read", "file": target, "file_sha256": "a" * 64})
        self.append_evidence({"source": "read", "file": target, "file_sha256": "b" * 64})

        result = self.lint()
        self.assertNotIn("unchanged_repeated_reads", {item["pattern"] for item in result["findings"]})

    def test_write_after_latest_validator_pass_is_reported(self):
        self.append_validator_evidence()
        self.append_evidence({"source": "write", "file": "src/app.py"})

        result = self.lint()
        finding = next(item for item in result["findings"]
                       if item["pattern"] == "stale_validator_pass")
        self.assertEqual(finding["stale_validator_results"], 1)
        self.assertEqual(
            finding["remediation"],
            "A write followed the latest validator PASS for a criterion. Re-run every assigned "
            "validator after the final edit before claiming completion.",
        )
        self.assertNotIn("src/app.py", json.dumps(result))

    def test_validator_after_write_is_not_reported_stale(self):
        self.append_evidence({"source": "write", "file": "src/app.py"})
        self.append_validator_evidence()

        result = self.lint()
        self.assertNotIn("stale_validator_pass", {item["pattern"] for item in result["findings"]})

    def test_truncation_is_explicit_and_bounds_failure_analysis(self):
        shutil.copyfile(ROOT / "tests/fixtures/traces/repeat-failure.jsonl",
                        self.session / "failures.jsonl")

        result = self.lint(max_events=2)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["inputs"]["failures"]["truncated"])
        self.assertNotIn("repeated_failed_action", {item["pattern"] for item in result["findings"]})
        self.assertTrue(any("truncated" in item for item in result["limitations"]))

    def test_byte_limit_is_not_exceeded(self):
        shutil.copyfile(ROOT / "tests/fixtures/traces/repeat-failure.jsonl",
                        self.session / "failures.jsonl")
        result = self.lint(max_bytes=1)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["inputs"]["failures"]["truncated"])
        self.assertLessEqual(result["inputs"]["failures"]["bytes_read"], 1)

    def test_malformed_lines_are_skipped_and_reported(self):
        (self.session / "failures.jsonl").write_text("not-json\n")
        result = self.lint()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["inputs"]["failures"]["malformed_lines"], 1)

    def test_cli_returns_deterministic_json_and_does_not_gate(self):
        self.append_evidence({"source": "write", "file": "src/app.py"})
        command = [sys.executable, str(ROOT / "gravitas_cli.py"), "trace-lint",
                   "--session-dir", str(self.session)]
        before = ((self.session / "evidence.jsonl").read_bytes(),
                  (self.session / "failures.jsonl").read_bytes())
        outputs = []
        for _ in range(2):
            result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            outputs.append(json.loads(result.stdout))
        self.assertEqual(outputs[0], outputs[1])
        self.assertTrue(outputs[0]["diagnostic_only"])
        self.assertEqual(before, ((self.session / "evidence.jsonl").read_bytes(),
                                  (self.session / "failures.jsonl").read_bytes()))

    def test_cli_rejects_out_of_range_limits_without_echoing_arguments(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "gravitas_cli.py"), "trace-lint", "--session-dir",
             str(self.session), "--max-events", "0"],
            cwd=ROOT, text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["reason"], "invalid_trace_limits")

    def test_readiness_docs_keep_partial_coverage_and_limits_explicit(self):
        atlas = (ROOT / "docs/research/failure-atlas.md").read_text(encoding="utf-8")
        roadmap = (ROOT / "docs/roadmap/next-generation.md").read_text(encoding="utf-8")
        readiness = (ROOT / "docs/production-readiness.md").read_text(encoding="utf-8")
        self.assertIn("F10 — Cumulative-effect / context-loss patterns unmitigated — PARTIAL", atlas)
        self.assertIn("do not record every tool call", " ".join(atlas.split()))
        self.assertIn("#63 Trace linter — partial", roadmap)
        self.assertIn("| Trace diagnostics | PARTIAL |", readiness)

    def test_unproductive_replanning_respects_anchored_resolutions_and_validator_pass(self):
        failures = [
            {"tool": "run_command", "fingerprint": f"fp-{i}", "error": "secret-token-xyz"}
            for i in range(3)
        ]
        (self.session / "failures.jsonl").write_text("".join(json.dumps(row) + "\n" for row in failures))
        self.append_evidence({"source": "write", "file": "src/a.py"})
        self.append_evidence({"source": "write", "file": "src/b.py"})

        result = self.lint()
        encoded = json.dumps(result)
        finding = next(item for item in result["findings"] if item["pattern"] == "unproductive_replanning")
        self.assertEqual(finding["unresolved_failures"], 3)
        self.assertEqual(finding["writes"], 2)
        self.assertEqual(finding["passing_validators"], 0)
        self.assertEqual(finding["confidence"], "diagnostic_only")
        self.assertNotIn("secret-token-xyz", encoded)
        self.assertNotIn("src/a.py", encoded)

        # Unanchored resolution marker must NOT clear unproductive_replanning.
        with (self.session / "failures.jsonl").open("a") as handle:
            handle.write(json.dumps({
                "fingerprint": "fp-0", "resolved": True, "resolution_id": "forged",
                "reason": "", "timestamp": "2026-12-01T00:00:00+00:00",
                "required_reads": [], "criterion_ids": [],
            }) + "\n")
        unanchored_result = self.lint()
        self.assertIn("unproductive_replanning", {item["pattern"] for item in unanchored_result["findings"]})

        # Anchored resolution clears fp-0, dropping unresolved_failures below threshold.
        marker = {
            "source": "failure_resolution",
            "fingerprint": "fp-0",
            "resolution_id": "res-0",
            "required_reads": ["src/a.py"],
            "criterion_ids": [],
            "reason": "fixed",
            "timestamp": "2026-12-01T00:00:01+00:00",
        }
        self.append_evidence(marker)
        failures.append({key: marker[key] for key in (
            "fingerprint", "resolution_id", "required_reads", "criterion_ids", "reason", "timestamp"
        )} | {"resolved": True})
        (self.session / "failures.jsonl").write_text("".join(json.dumps(row) + "\n" for row in failures))
        resolved_result = self.lint()
        self.assertNotIn("unproductive_replanning", {item["pattern"] for item in resolved_result["findings"]})

    def test_high_impact_unverified_edits_omits_paths_and_clears_on_validator_pass(self):
        for name in ("src/secret_one.py", "src/secret_two.py", "src/secret_three.py"):
            self.append_evidence({"source": "write", "file": name})

        result = self.lint()
        encoded = json.dumps(result)
        finding = next(item for item in result["findings"] if item["pattern"] == "high_impact_unverified_edits")
        self.assertEqual(finding["distinct_files"], 3)
        self.assertEqual(finding["unverified_writes"], 3)
        self.assertNotIn("secret_one.py", encoded)

        self.append_validator_evidence()
        cleared = self.lint()
        self.assertNotIn("high_impact_unverified_edits", {item["pattern"] for item in cleared["findings"]})

    def test_completion_contradiction_flags_pass_with_nonzero_exit_without_raw_text(self):
        self.append_evidence({
            "source": "validator",
            "validator_id": "unit",
            "criterion_ids": ["AC1"],
            "command": ["python3", "-c", "pass"],
            "command_sha256": "0" * 64,
            "contract_sha256": "0" * 64,
            "contract_changed": False,
            "validation_start_head": None,
            "working_directory": str(self.root),
            "exit_code": 1,
            "stdout_sha256": "0" * 64,
            "stderr_sha256": "0" * 64,
            "working_tree_sha256": None,
            "git_snapshot_status": "not_git",
            "source_snapshot_changed": None,
            "source_snapshot_incomplete": False,
            "duration_ms": 0,
            "timed_out": False,
            "leftover_processes": False,
            "evidence": "secret-output-leak",
            "verdict": "PASS",
        })

        result = self.lint()
        encoded = json.dumps(result)
        finding = next(item for item in result["findings"] if item["pattern"] == "completion_contradiction")
        self.assertEqual(finding["contradictory_passes"], 1)
        self.assertEqual(finding["confidence"], "diagnostic_only")
        self.assertNotIn("secret-output-leak", encoded)

    def test_excessive_ledger_actions_triggers_above_threshold(self):
        (self.session / "failures.jsonl").write_text(
            "".join(json.dumps({"tool": "run_command", "fingerprint": f"u-{i}"}) + "\n" for i in range(201))
        )

        result = self.lint()
        finding = next(item for item in result["findings"] if item["pattern"] == "excessive_ledger_actions")
        self.assertEqual(finding["total_actions"], 201)
        self.assertEqual(finding["threshold"], 200)
        self.assertEqual(finding["confidence"], "diagnostic_only")


if __name__ == "__main__":
    unittest.main()
