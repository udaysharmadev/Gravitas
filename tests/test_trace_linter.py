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
from gravitas_trace import MAX_STATE_BYTES, _fresh_owned_pass, _stale_validator_passes, lint_trace


class TraceLinterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.session = self.root / ".gravitas/sessions/task"
        self.session.mkdir(parents=True)
        (self.session / "evidence.jsonl").write_text("")
        (self.session / "failures.jsonl").write_text("")
        (self.session / "state.json").write_text("{}")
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

    def test_consecutive_native_validators_do_not_stale_earlier_criteria(self):
        evidence = []
        for key in ("a", "b"):
            wrapper = {"source": "write", "mutation_kind": "native_validator", "mutation_id": key * 64}
            evidence.extend([
                dict(wrapper, mutation_phase="intent"),
                {"source": "validator", "validator_id": key, "criterion_ids": [key], "verdict": "PASS"},
                dict(wrapper, mutation_phase="completion"),
            ])
        self.assertEqual(_stale_validator_passes(evidence), 0)
        self.assertFalse(_fresh_owned_pass(evidence))
        evidence.insert(3, {"source": "write", "file": "src/app.py"})
        self.assertEqual(_stale_validator_passes(evidence), 1)

    def test_native_validator_requires_a_correlated_successful_run(self):
        def run(key):
            wrapper = dict(source="write", mutation_kind="native_validator",
                           mutation_id=key * 64, native_command_sha256="0" * 64)
            binding = dict(validator_id=key, criterion_ids=[key], contract_sha256="1" * 64)
            return [
                dict(wrapper, **binding, mutation_phase="intent", event_hash=key * 64,
                     native_validator_command_sha256="2" * 64),
                dict(binding, source="validator", verdict="PASS", native_operation_id=key * 64,
                     event_hash=("3" + key) * 32, validation_start_head=key * 64, command_sha256="2" * 64,
                     exit_code=0, timed_out=False, leftover_processes=False, source_snapshot_incomplete=False,
                     git_snapshot_status="captured", working_tree_sha256="4" * 64, source_snapshot_changed=False),
                dict(wrapper, mutation_phase="completion", success=True, event_hash=("5" + key) * 32),
            ]

        first = run("a")
        intent, result, completion = run("b")
        both = first + [intent, result, completion]
        self.assertEqual(_stale_validator_passes(both), 0)
        self.assertTrue(_fresh_owned_pass(both))
        changed = first + [intent, dict(result, working_tree_sha256="f" * 64), completion]
        self.assertEqual(_stale_validator_passes(changed), 1)
        self.assertTrue(_fresh_owned_pass(changed))
        for events in ([intent], [completion], [intent, completion],
                       [intent, dict(result, verdict="FAIL"), completion],
                       [intent, result, dict(completion, success=False)],
                       [intent, result, dict(completion, mutation_id="c" * 64)],
                       [intent, result, dict(completion, native_command_sha256="c" * 64)],
                       [intent, result, completion, completion]):
            with self.subTest(events=events):
                self.assertGreaterEqual(_stale_validator_passes(first + events), 1)
                self.assertFalse(_fresh_owned_pass(first + events))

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

    def test_excessive_tool_call_detector_has_exact_remediation(self):
        for index in range(3):
            self.append_evidence({"source": "read", "file": f"src/{index}.py",
                                  "file_sha256": f"{index + 1:064x}"})
        (self.session / "failures.jsonl").write_text(
            json.dumps({"tool": "run_command", "fingerprint": "a" * 16}) + "\n"
        )

        result = self.lint(max_tool_calls=3)
        finding = next(item for item in result["findings"]
                       if item["pattern"] == "excessive_tool_calls")
        self.assertEqual(finding["count"], 4)
        self.assertEqual(
            finding["remediation"],
            "Session logged 4 actions (budget 3) without converging — narrow scope, compact progress with "
            "`gravitas summarize`, or split remaining work into a focused child contract.",
        )

    def test_unproductive_replanning_detector_has_exact_remediation(self):
        (self.session / "state.json").write_text(
            json.dumps({"phase": "replan", "replan_count": 2}), encoding="utf-8"
        )
        for target in ("src/a.py", "src/b.py"):
            self.append_evidence({"source": "write", "file": target})
        (self.session / "failures.jsonl").write_text("".join(
            json.dumps({"tool": "run_command", "fingerprint": str(index)}) + "\n"
            for index in range(3)
        ))

        result = self.lint()
        finding = next(item for item in result["findings"]
                       if item["pattern"] == "unproductive_replanning")
        self.assertEqual(
            finding["remediation"],
            "Unproductive replanning loop (3 failures, 2 writes, 0 owned validator PASSes) — isolate a minimal failing reproducer via "
            "`gravitas repro` before editing again.",
        )

    def test_unproductive_replanning_only_clears_after_anchored_resolution(self):
        for target in ("src/a.py", "src/b.py"):
            self.append_evidence({"source": "write", "file": target})
        failures = [
            {"tool": "run_command", "fingerprint": f"fp-{index}"}
            for index in range(3)
        ]
        forged = [
            {"fingerprint": f"fp-{index}", "resolved": True,
             "resolution_id": f"forged-{index}", "reason": "fixed",
             "timestamp": "2026-12-01T00:00:00+00:00",
             "required_reads": [f"src/{index}.py"], "criterion_ids": []}
            for index in range(2)
        ]
        path = self.session / "failures.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in failures + forged))

        result = self.lint()
        self.assertIn("unproductive_replanning", {item["pattern"] for item in result["findings"]})

        markers = []
        for index in range(2):
            marker = {
                "source": "failure_resolution", "fingerprint": f"fp-{index}",
                "resolution_id": f"resolution-{index}", "reason": "fixed",
                "timestamp": f"2026-12-01T00:00:0{index}+00:00",
                "required_reads": [f"src/{index}.py"], "criterion_ids": [],
            }
            self.append_evidence(marker)
            markers.append({key: marker[key] for key in (
                "fingerprint", "resolution_id", "reason", "timestamp",
                "required_reads", "criterion_ids",
            )} | {"resolved": True})
        path.write_text("".join(json.dumps(row) + "\n" for row in failures + forged + markers))

        result = self.lint()
        self.assertNotIn("unproductive_replanning", {item["pattern"] for item in result["findings"]})

    def test_premature_completion_detector_requires_fresh_owned_pass(self):
        (self.session / "state.json").write_text(
            json.dumps({"phase": "complete", "claimed_success": True}), encoding="utf-8"
        )
        self.append_evidence({"source": "write", "file": "src/app.py"})

        result = self.lint()
        finding = next(item for item in result["findings"]
                       if item["pattern"] == "premature_completion")
        self.assertEqual(
            finding["remediation"],
            "Premature completion claim: self-review or stale runs never clear the gate. "
            "Run declared validators with `gravitas validator` and verify with `gravitas verify`.",
        )

    def test_fresh_owned_pass_clears_completion_and_high_impact_diagnostics(self):
        (self.session / "state.json").write_text(
            json.dumps({"phase": "complete", "claimed_success": True}), encoding="utf-8"
        )
        self.append_evidence({"source": "write", "file": "src/auth/session.py"})
        self.append_validator_evidence()

        result = self.lint()
        patterns = {item["pattern"] for item in result["findings"]}
        self.assertNotIn("premature_completion", patterns)
        self.assertNotIn("high_impact_unverified_edits", patterns)

    def test_high_impact_unverified_edits_omit_path_names(self):
        target = "private/project/auth/session.py"
        self.append_evidence({"source": "write", "file": target})

        result = self.lint()
        finding = next(item for item in result["findings"]
                       if item["pattern"] == "high_impact_unverified_edits")
        self.assertEqual(finding["evidence"]["unverified_file_count"], 1)
        self.assertEqual(
            finding["remediation"],
            "High-impact unverified edits across 1 file(s) with no post-edit check — "
            "run targeted validation (`gravitas validators --changed ...`) before continuing.",
        )
        self.assertNotIn(target, json.dumps(result))

    def test_pass_claim_with_failed_tool_output_is_reported_without_output(self):
        self.append_evidence({
            "source": "test_run", "verdict": "PASS", "success": False,
            "exit_code": 1, "output_snippet": "FAILED tests/test_private.py :: AssertionError",
            "evidence": "test runner returned a failure",
        })

        result = self.lint()
        finding = next(item for item in result["findings"]
                       if item["pattern"] == "completion_vs_tool_output_contradiction")
        self.assertEqual(
            finding["remediation"],
            "Completion-vs-tool-output contradiction (success=false, nonzero_exit_code, failure_text_in_output) — "
            "treat the verdict as FAIL, inspect the failing run, and do not report completion until the validator exits 0 cleanly.",
        )
        self.assertNotIn("tests/test_private.py", json.dumps(result))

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

    def test_oversized_state_is_bounded_and_marks_analysis_partial(self):
        (self.session / "state.json").write_text(
            json.dumps({"phase": "done", "private": "secret"})
            + " " * MAX_STATE_BYTES,
        )

        result = self.lint()

        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["inputs"]["state"]["oversized"])
        self.assertNotIn("premature_completion", {row["pattern"] for row in result["findings"]})
        self.assertNotIn("secret", json.dumps(result))
        self.assertTrue(any("State metadata was unavailable or invalid" in item
                            for item in result["limitations"]))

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
        self.assertIn("host ledgers do not capture every tool call", " ".join(atlas.split()))
        self.assertIn("#63 Trace linter — partial", roadmap)
        self.assertIn("| Trace diagnostics | PARTIAL |", readiness)


if __name__ == "__main__":
    unittest.main()
