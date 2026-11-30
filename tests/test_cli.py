"""Phase 8 CLI tests: init auto-detect, explain, migrate, update, doctor."""
import json
import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]

sys.path.insert(0, str(ROOT))
from gravitas_init import detect_hosts


def cli(*args, cwd=ROOT):
    result = subprocess.run(
        [sys.executable, str(ROOT / "gravitas_cli.py"), *args],
        text=True, capture_output=True, cwd=cwd, check=False)
    return result


class DetectHostsTests(unittest.TestCase):
    def test_opencode_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "opencode.json").write_text("{}")
            self.assertEqual(detect_hosts(Path(tmp)), ["opencode"])

    def test_antigravity_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".agents").mkdir()
            self.assertEqual(detect_hosts(Path(tmp)), ["antigravity"])

    def test_no_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(detect_hosts(Path(tmp)), [])


class InitAutoTests(unittest.TestCase):
    def test_auto_installs_detected_host_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".opencode").mkdir()
            result = cli("init", "--root", tmp, cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertEqual(output["hosts"], ["opencode"])
            self.assertTrue((Path(tmp) / ".agents" / "skills" / "gravitas" / "SKILL.md").is_file())
            self.assertTrue((Path(tmp) / ".opencode" / "plugins" / "gravitas.js").is_file())

    def test_explicit_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = cli("init", "--host", "antigravity", "--root", tmp, cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((Path(tmp) / ".opencode").exists())


class ExplainTests(unittest.TestCase):
    def make_session(self, root):
        base = Path(root) / ".gravitas" / "sessions" / "s1"
        base.mkdir(parents=True)
        (base / "contract.json").write_text(json.dumps({
            "mode": "implement", "objective": "fix login",
            "acceptance_criteria": [{"id": "AC-1", "statement": "login works"}],
            "allowed_write_scope": ["src/"]}))
        (base / "state.json").write_text(json.dumps(
            {"phase": "verify", "next_action": "run tests"}))
        (base / "coverage.json").write_text(json.dumps({"AC-1": "PENDING"}))
        (base / "evidence.jsonl").write_text("")
        (base / "failures.jsonl").write_text("")
        return base

    def test_explain_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = self.make_session(tmp)
            result = cli("explain", "--session-dir", str(session), cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("fix login", result.stdout)
            self.assertIn("[PENDING] AC-1", result.stdout)
            self.assertIn("Evidence deficit", result.stdout)

    def test_explain_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = self.make_session(tmp)
            result = cli("explain", "--session-dir", str(session), "--json", cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(data["objective"], "fix login")
            self.assertTrue(data["deficit"])

    def test_explain_missing_dir(self):
        result = cli("explain", "--session-dir", "/nope/nothing", cwd=ROOT)
        self.assertNotEqual(result.returncode, 0)


class MigrateTests(unittest.TestCase):
    def test_mode_aliases_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / ".gravitas" / "sessions" / "old"
            base.mkdir(parents=True)
            (base / "contract.json").write_text(json.dumps(
                {"mode": "plan-only", "objective": "x",
                 "acceptance_criteria": [{"id": "AC-1", "statement": "y"}]}))
            result = cli("migrate", "--root", tmp, cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertEqual(len(output["migrated"]), 1)
            contract = json.loads((base / "contract.json").read_text())
            self.assertEqual(contract["mode"], "plan")

    def test_issues_reported_not_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / ".gravitas" / "sessions" / "odd"
            base.mkdir(parents=True)
            (base / "contract.json").write_text(json.dumps({"mode": "yolo"}))
            result = cli("migrate", "--root", tmp, cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertTrue(output["issues"])


class UpdateTests(unittest.TestCase):
    def test_update_without_check(self):
        result = cli("update", cwd=ROOT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("installed", json.loads(result.stdout))

    def test_bench_doctor_delegates(self):
        result = cli("bench", "doctor", cwd=ROOT)
        output = result.stdout + result.stderr
        # Delegation must reach the bench doctor; readiness depends on the
        # external `agy` CLI which is absent in CI.
        self.assertIn("Benchmark readiness:", result.stdout)
        if shutil.which("agy") is None:
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("BLOCKED", result.stdout)
        else:
            self.assertEqual(result.returncode, 0, output)
            self.assertIn("Benchmark readiness: PASS", result.stdout)


class DoctorTests(unittest.TestCase):
    def test_doctor_reports_adapter_and_project_keys(self):
        result = cli("doctor", cwd=ROOT)
        self.assertEqual(result.returncode, 0, result.stdout)
        checks = json.loads(result.stdout)
        for key in ("adapters", "project_opencode_contract", "project_opencode_skill"):
            self.assertIn(key, checks)
        self.assertTrue(checks["adapters"])


class ValidatorsPlanTests(unittest.TestCase):
    def test_malformed_cached_entry_is_rebuilt(self):
        import gravitas_cli  # Adds the runtime scripts to the import path.
        import gravitas_repo
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "module.py").write_text("def f(): pass\n")
            cache = root / ".gravitas" / "repo-index.json"
            cache.parent.mkdir()
            cache.write_text(json.dumps({"version": gravitas_repo.INDEX_VERSION, "root": str(root.resolve()),
                                         "files": {"module.py": None}, "limitations": []}))
            result = cli("validators", "--root", tmp, "--changed", "module.py")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["plan"]["graph_uncertainty"], [])

    def test_missing_changed_file_expands_suite_and_reports_uncertainty(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Makefile").write_text("test:\n\ttrue\n")
            result = cli("validators", "--root", tmp, "--changed", "deleted.py")
            self.assertEqual(result.returncode, 0, result.stderr)
            plan = json.loads(result.stdout)["plan"]
            self.assertEqual(plan["graph_uncertainty"],
                             [{"reason": "target-not-indexed", "target": "deleted.py"}])
            self.assertIn("make-test", plan["rungs"]["suite"]["validators"])
            self.assertIn("suite commands may include tests", plan["rungs"]["suite"]["note"])

    def test_existing_absolute_target_is_resolved_before_lookup(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "module.py"
            target.write_text("def f():\n    pass\n")
            result = cli("validators", "--root", tmp, "--changed", str(target))
            self.assertEqual(result.returncode, 0, result.stderr)
            plan = json.loads(result.stdout)["plan"]
            self.assertEqual(plan["graph_uncertainty"], [])
            self.assertEqual(plan["rungs"]["suite"]["validators"], [])

    def test_index_failure_and_truncated_context_expand_suite(self):
        import argparse
        import gravitas_cli
        import gravitas_repo
        args = argparse.Namespace(root=".", changed=["gravitas_cli.py"], depth="targeted",
                                  failure_evidence=False, release=False)
        for mock_index, mock_context, reason in [
            (OSError("unreadable"), None, "index-unavailable"),
            ({"files": {"gravitas_cli.py": {}}},
             {"files": ["gravitas_cli.py"], "omitted_files": ["other.py"]},
             "dependency-context-truncated"),
        ]:
            with self.subTest(reason=reason), patch.object(gravitas_repo, "get_index") as get_index, \
                    patch.object(gravitas_repo, "context_for", return_value=mock_context), \
                    redirect_stdout(io.StringIO()) as out:
                if isinstance(mock_index, OSError):
                    get_index.side_effect = mock_index
                else:
                    get_index.return_value = mock_index
                self.assertEqual(gravitas_cli.cmd_validators(args), 0)
                plan = json.loads(out.getvalue())["plan"]
                self.assertEqual(plan["graph_uncertainty"][0]["reason"], reason)
                self.assertIn("dependency-graph-uncertain", plan["reasons"])
                self.assertTrue(plan["rungs"]["suite"]["note"].startswith("expanded"))

    def test_file_limit_expands_even_when_changed_target_is_indexed(self):
        import argparse
        import gravitas_cli
        import gravitas_repo
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("def f(): pass\n")
            (root / "b.py").write_text("from a import f\n")
            (root / "Makefile").write_text("test:\n\ttrue\n")
            args = argparse.Namespace(root=tmp, changed=["a.py"], depth="targeted",
                                      failure_evidence=False, release=False)
            with patch.object(gravitas_repo, "MAX_FILES", 1), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(gravitas_cli.cmd_validators(args), 0)
            plan = json.loads(out.getvalue())["plan"]
            self.assertIn({"reason": "source-file-limit"}, plan["graph_uncertainty"])
            self.assertIn("make-test", plan["rungs"]["suite"]["validators"])


if __name__ == "__main__":
    unittest.main()
