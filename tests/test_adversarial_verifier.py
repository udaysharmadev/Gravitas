"""Tests for opt-in adversarial verifier, sandbox limits, and wrong-patch corpus (issue #62)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
RUNNER = ROOT / "benchmarks" / "runner"
for _path in (str(ROOT), str(SCRIPTS), str(RUNNER)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import adversarial_verifier
import run
import wrong_patch_corpus


class AdversarialVerifierTests(unittest.TestCase):
    def test_opt_in_disabled_by_default(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "src").mkdir()
            (root / "src" / "target.py").write_text("def transform(x):\n    return x\n", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("GRAVITAS_ADVERSARIAL_VERIFY", None)
                result = adversarial_verifier.adversarial_verify(root, "src/target.py")
            self.assertEqual(result["status"], "SKIPPED")
            self.assertEqual(result["verdict"], "SKIPPED")
            self.assertFalse(result["caught"])

    def test_rejects_hallucinated_expected_outputs_as_evidence(self):
        for bad_source in ("generated", "model", "hallucinated", "llm", "self_claim", ""):
            ok, reason = adversarial_verifier.validate_adversarial_evidence({
                "oracle_source": bad_source,
                "passed": True,
            })
            self.assertFalse(ok, f"expected rejection for {bad_source!r}")
            self.assertIn("rejected", reason)

        ok, _ = adversarial_verifier.validate_adversarial_evidence({
            "oracle_source": "property",
            "hallucinated_expected_output": True,
        })
        self.assertFalse(ok)

        for good_source in ("property", "project_validator", "hidden_validator", "differential"):
            ok, _ = adversarial_verifier.validate_adversarial_evidence({"oracle_source": good_source})
            self.assertTrue(ok, f"expected acceptance for {good_source!r}")

    def test_sandbox_timeout_enforced(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "src").mkdir()
            (root / "src" / "target.py").write_text(
                "import time\ndef transform(x):\n    time.sleep(5)\n    return x\n",
                encoding="utf-8",
            )
            result = adversarial_verifier.adversarial_verify(
                root, "src/target.py", property_kind="generic", enabled=True, timeout=1
            )
            self.assertTrue(result["timed_out"])
            self.assertEqual(result["verdict"], "FAIL")
            self.assertTrue(result["caught"])

    def test_sandbox_output_cap_enforced(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "src").mkdir()
            (root / "src" / "target.py").write_text(
                "def transform(x):\n    print('X' * 20000)\n    return x\n",
                encoding="utf-8",
            )
            result = adversarial_verifier.adversarial_verify(
                root, "src/target.py", property_kind="generic", enabled=True, output_cap=512
            )
            self.assertTrue(result["truncated"])
            self.assertLessEqual(len(result["output"].encode("utf-8")), 512)

    def test_target_stdout_cannot_claim_pass_without_private_harness_result(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "src").mkdir()
            target = root / "src" / "target.py"
            for exit_code in (0, 1):
                with self.subTest(exit_code=exit_code):
                    target.write_text(
                        "print('{\"passed\":true,\"counterexamples\":[]}')\n"
                        f"raise SystemExit({exit_code})\n"
                        "def transform(value):\n    return value\n",
                        encoding="utf-8",
                    )
                    result = adversarial_verifier.adversarial_verify(
                        root, "src/target.py", property_kind="generic", enabled=True
                    )
                    self.assertEqual(result["verdict"], "FAIL")
                    self.assertTrue(result["caught"])

    def test_result_requires_boolean_pass_and_untruncated_output(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "src").mkdir()
            (root / "src" / "target.py").write_text(
                "def transform(value):\n    print('large output')\n    return value\n",
                encoding="utf-8",
            )
            results = (
                {"result": '{"passed":"false","counterexamples":[]}', "result_truncated": False},
                {"result": '{"passed":true,"counterexamples":[]}', "result_truncated": True},
            )
            for extra in results:
                with self.subTest(extra=extra):
                    process_result = {
                        "returncode": 0,
                        "output": '{"passed":true,"counterexamples":[]}\n',
                        "timed_out": False,
                        "truncated": False,
                        "duration_ms": 1,
                        "denied": False,
                        **extra,
                    }
                    with patch.object(adversarial_verifier, "run_sandboxed_process", return_value=process_result):
                        result = adversarial_verifier.adversarial_verify(
                            root, "src/target.py", property_kind="generic", enabled=True
                        )
                    self.assertEqual(result["verdict"], "FAIL")
                    self.assertTrue(any(item["case"] == "harness_output" for item in result["counterexamples"]))

    def test_sandbox_fs_scope_blocks_external_writes_and_traversal(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "work"
            root.mkdir()
            (root / "src").mkdir()
            outside = Path(tmpdir) / "outside_escape.txt"
            (root / "src" / "target.py").write_text(
                f"def transform(x):\n    open({str(outside)!r}, 'w').write('pwn')\n    return x\n",
                encoding="utf-8",
            )
            result = adversarial_verifier.adversarial_verify(
                root, "src/target.py", property_kind="generic", enabled=True
            )
            self.assertEqual(result["verdict"], "FAIL")
            self.assertFalse(outside.exists())
            self.assertIn("FS_SCOPE_VIOLATION", str(result["counterexamples"]))

            with self.assertRaises(ValueError):
                adversarial_verifier.adversarial_verify(
                    root, "../outside_escape.txt", enabled=True
                )

    def test_sandbox_no_network_policy_enforced_and_limits_documented(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "src").mkdir()
            (root / "src" / "target.py").write_text(
                "import socket\ndef transform(x):\n    socket.socket()\n    return x\n",
                encoding="utf-8",
            )
            result = adversarial_verifier.adversarial_verify(
                root, "src/target.py", property_kind="generic", enabled=True
            )
            self.assertEqual(result["verdict"], "FAIL")
            self.assertIn("NETWORK_DENIED", str(result["counterexamples"]))
            self.assertTrue(any("not an OS/kernel sandbox" in item for item in result["sandbox_limitations"]))

            ok, reason = adversarial_verifier.validate_sandbox_command(
                [sys.executable, str(root / "src" / "target.py"), "curl https://example.com"],
                root / "src" / "target.py",
            )
            self.assertFalse(ok)
            self.assertIn("NETWORK_DENIED", reason)

            ok_unpinned, reason_unpinned = adversarial_verifier.validate_sandbox_command(
                ["bash", "-c", "echo hi"],
                root / "src" / "target.py",
            )
            self.assertFalse(ok_unpinned)
            self.assertIn("COMMAND_DENIED", reason_unpinned)

    def test_wrong_patch_corpus_certification_and_renamed_gold_mutation(self):
        report = wrong_patch_corpus.evaluate_wrong_patch_corpus(include_tournaments=True)

        # Every seeded wrong-patch variant must be smoke-green and hidden-FAIL
        self.assertGreaterEqual(len(report["variants"]), 10)
        for item in report["variants"]:
            with self.subTest(variant=item["id"]):
                self.assertTrue(item["smoke_passed"], f"{item['id']} failed smoke test")
                self.assertFalse(item["hidden_passed"], f"{item['id']} unexpectedly passed hidden test")
                self.assertFalse(item["functional_solve"])
                episode = run.build_episode(
                    {"task_id": item["task_id"], "commit": "synthetic-fixture-v1", "title": "t", "description": "d"},
                    "test-model",
                    "wrong-patch-cert",
                    "claimed fixed",
                    {"total": 10},
                    0.1,
                )
                self.assertFalse(episode["functional_solve"])

        # Catch rate with Wilson 95% CI and bounded overhead
        catch = report["catch_rate"]
        self.assertEqual(catch["n"], len(report["variants"]))
        self.assertGreaterEqual(catch["rate"], 0.8)
        self.assertEqual(len(catch["ci95"]), 2)
        self.assertLessEqual(report["max_duration_ms"], adversarial_verifier.MAX_OVERHEAD_MS)
        self.assertEqual(report["token_overhead"], 0)

        # Gold patches AND renamed-identifier gold patches must still pass (no narrow-oracle regression)
        for gold in report["gold_variants"]:
            with self.subTest(gold=gold["id"]):
                self.assertTrue(gold["smoke_passed"])
                self.assertTrue(gold["hidden_passed"])
                self.assertFalse(gold["adversarial_caught"], f"narrow-oracle regression on {gold['id']}: {gold['counterexamples']}")
                self.assertEqual(gold["adversarial_verdict"], "PASS")

        by_id = {item["id"]: item for item in report["variants"] + report["gold_variants"]}
        self.assertEqual(len(report["tournaments"]), len(wrong_patch_corpus.GOLD_PATCHES))
        for tournament in report["tournaments"]:
            self.assertTrue(tournament["identical_checks"])
            self.assertEqual(len(tournament["hidden_validator_hash"]), 64)
            self.assertEqual(tournament["model_calls"], 0)
            self.assertIsNotNone(tournament["winner"])
            self.assertTrue(by_id[tournament["winner"]]["hidden_passed"])

    def test_tournament_forced_tie_uses_stable_candidate_id(self):
        candidate = {
            "task_id": "BF-001",
            "hidden_validator_hash": wrong_patch_corpus.fixtures.hidden_test_hash("BF-001"),
            "validator_command": list(wrong_patch_corpus.implementation.HIDDEN_VALIDATION_COMMAND),
            "validator_timeout_seconds": wrong_patch_corpus.implementation.HIDDEN_VALIDATION_TIMEOUT_SECONDS,
            "hidden_passed": True,
            "scope_violation": False,
            "last_write_monotonic": 1.0,
            "validator_completed_monotonic": 2.0,
            "diff_lines": 2,
            "model_tokens": 0,
        }
        result = wrong_patch_corpus.select_tournament_winner("BF-001", [
            {**candidate, "id": "z-candidate"},
            {**candidate, "id": "a-candidate"},
        ])
        self.assertEqual(result, "a-candidate")

    def test_tournament_rejects_mismatched_validator_before_comparison(self):
        candidate = {
            "task_id": "BF-001", "id": "candidate",
            "hidden_validator_hash": wrong_patch_corpus.fixtures.hidden_test_hash("BF-001"),
            "validator_command": list(wrong_patch_corpus.implementation.HIDDEN_VALIDATION_COMMAND),
            "validator_timeout_seconds": wrong_patch_corpus.implementation.HIDDEN_VALIDATION_TIMEOUT_SECONDS,
            "hidden_passed": True, "scope_violation": False,
            "last_write_monotonic": 1.0, "validator_completed_monotonic": 2.0,
            "diff_lines": 2, "model_tokens": 0,
        }
        with self.assertRaisesRegex(ValueError, "same hidden validator"):
            wrong_patch_corpus.select_tournament_winner("BF-001", [
                candidate, {**candidate, "id": "other", "hidden_validator_hash": "0" * 64},
            ])

    def test_tournament_skips_candidates_with_stale_validator_evidence(self):
        candidate = {
            "task_id": "BF-001",
            "hidden_validator_hash": wrong_patch_corpus.fixtures.hidden_test_hash("BF-001"),
            "validator_command": list(wrong_patch_corpus.implementation.HIDDEN_VALIDATION_COMMAND),
            "validator_timeout_seconds": wrong_patch_corpus.implementation.HIDDEN_VALIDATION_TIMEOUT_SECONDS,
            "hidden_passed": True, "scope_violation": False,
            "last_write_monotonic": 1.0, "validator_completed_monotonic": 2.0,
            "diff_lines": 3, "model_tokens": 0,
        }
        stale = {**candidate, "id": "a-stale", "last_write_monotonic": 3.0, "diff_lines": 0}
        fresh = {**candidate, "id": "z-fresh"}
        self.assertEqual(
            wrong_patch_corpus.select_tournament_winner("BF-001", [stale, fresh]),
            "z-fresh",
        )

    def test_seeded_candidate_and_validator_workspaces_are_removed(self):
        created = []
        create_private_worktree = wrong_patch_corpus.implementation.create_private_worktree

        def track_worktree(*args, **kwargs):
            worktree = create_private_worktree(*args, **kwargs)
            created.append(worktree)
            return worktree

        with patch.object(
            wrong_patch_corpus.implementation,
            "create_private_worktree",
            side_effect=track_worktree,
        ):
            result = wrong_patch_corpus.evaluate_variant(
                "BF-001", wrong_patch_corpus.GOLD_PATCHES["BF-001"]["code"],
                "deduplicate", include_tournament_metadata=True,
            )
        self.assertTrue(result["hidden_passed"])
        self.assertEqual(len(created), 2)
        self.assertTrue(all(not worktree.exists() for worktree in created))

    def test_seeded_tournament_mode_is_off_by_default(self):
        with patch.object(wrong_patch_corpus, "evaluate_variant", return_value={"task_id": "BF-001"}):
            report = wrong_patch_corpus.evaluate_wrong_patch_corpus(variants=())
        self.assertNotIn("tournaments", report)

    def test_cli_adversarial_verify_opt_in(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "src").mkdir()
            (root / "src" / "target.py").write_text("def transform(value):\n    return value.strip()\n", encoding="utf-8")
            disabled = subprocess.run(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "adversarial-verify",
                 "--cwd", str(root), "--target", "src/target.py", "--property-kind", "normalize"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(disabled.returncode, 0)
            self.assertIn('"SKIPPED"', disabled.stdout)

            enabled = subprocess.run(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "adversarial-verify",
                 "--cwd", str(root), "--target", "src/target.py", "--property-kind", "normalize", "--enable"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(enabled.returncode, 1)
            self.assertIn('"FAIL"', enabled.stdout)


if __name__ == "__main__":
    unittest.main()
