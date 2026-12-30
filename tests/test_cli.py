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


class CancelChildrenTests(unittest.TestCase):
    def test_cancel_children_revokes_parent_registrations(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Path(tmp) / ".gravitas" / "sessions" / "parent"
            session.mkdir(parents=True)
            (session / "state.json").write_text(json.dumps({"child_sessions": [
                {"key": "child", "pending_key": "pending-child", "status": "incomplete", "criteria": ["AC1"]}
            ]}))
            result = cli("cancel-children", "--session-dir", str(session),
                         "--reason", "parent cancellation", cwd=tmp)
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertEqual(output["cancelled"], ["child"])
            self.assertFalse(output["processes_stopped"])
            state = json.loads((session / "state.json").read_text())
            registration = state["child_sessions"][0]
            self.assertEqual(registration["status"], "cancelled")
            self.assertEqual(registration["terminal_reason"], "parent cancellation")

    def test_cancel_children_rejects_a_session_outside_current_workspace(self):
        with tempfile.TemporaryDirectory() as outside, tempfile.TemporaryDirectory() as workspace:
            session = Path(outside) / "parent"
            session.mkdir()
            (session / "state.json").write_text(json.dumps({"child_sessions": []}))
            result = cli("cancel-children", "--session-dir", str(session), cwd=workspace)
            self.assertEqual(result.returncode, 1)
            self.assertIn("under this workspace", json.loads(result.stdout)["error"])

    def test_cancel_children_if_active_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Path(tmp) / ".gravitas" / "sessions" / "parent"
            session.mkdir(parents=True)
            (session / "state.json").write_text(json.dumps({"child_sessions": [
                {"key": "child-1", "pending_key": "pending-1", "status": "incomplete", "criteria": ["AC1"]}
            ]}))
            first = cli("cancel-children", "--session-dir", str(session),
                        "--child-key", "child-1", "--reason", "first", cwd=tmp)
            self.assertEqual(first.returncode, 0, first.stderr)
            second = cli("cancel-children", "--session-dir", str(session),
                         "--child-key", "child-1", "--if-active", "--reason", "second", cwd=tmp)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(json.loads(second.stdout)["cancelled"], [])
            reg = json.loads((session / "state.json").read_text())["child_sessions"][0]
            self.assertEqual(reg["terminal_reason"], "first")

    def test_reconcile_children_dry_run_and_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Path(tmp) / ".gravitas" / "sessions" / "parent"
            session.mkdir(parents=True)
            (session / "state.json").write_text(json.dumps({"child_sessions": [
                {"key": "child-done", "status": "complete", "criteria": []},
                {"key": "child-orphan", "status": "incomplete", "criteria": ["AC1"]},
                {"key": "child-live", "status": "incomplete", "criteria": ["AC2"]},
            ]}))
            dry = cli("reconcile-children", "--session-dir", str(session), "--dry-run", cwd=tmp)
            self.assertEqual(dry.returncode, 0, dry.stderr)
            dry_data = json.loads(dry.stdout)
            self.assertTrue(dry_data["dry_run"])
            orphan_info = next(c for c in dry_data["children"] if c["key"] == "child-orphan")
            self.assertEqual(orphan_info["orphaned_hint"], "missing_session_dir")
            applied = cli("reconcile-children", "--session-dir", str(session),
                          "--active-id", "child-live", "--reason", "confirmed dead", cwd=tmp)
            self.assertEqual(applied.returncode, 0, applied.stderr)
            data = json.loads(applied.stdout)
            self.assertEqual(data["cancelled"], ["child-orphan"])
            self.assertEqual(data["skipped_active"], ["child-live"])
            self.assertEqual(data["preserved_complete"], ["child-done"])
            state = json.loads((session / "state.json").read_text())
            statuses = {c["key"]: c["status"] for c in state["child_sessions"]}
            self.assertEqual(statuses, {
                "child-done": "complete",
                "child-orphan": "cancelled",
                "child-live": "incomplete",
            })


class ScoutCommandTests(unittest.TestCase):
    def make_repo(self, root):
        (Path(root) / "target.py").write_text("def changed_entry():\n    return 1\n")
        (Path(root) / "consumer.py").write_text(
            "from target import changed_entry\nchanged_entry()\n")

    def test_scout_emits_bounded_list_and_decide_uses_it_for_context_depth(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make_repo(tmp)
            scout = cli("scout", "--root", tmp, "--changed", "target.py",
                        "--symptom", "changed_entry failed", "--budget-lines", "10")
            self.assertEqual(scout.returncode, 0, scout.stderr + scout.stdout)
            result = json.loads(scout.stdout)
            self.assertEqual(result["status"], "ok")
            self.assertLessEqual(result["line_budget"]["used"], 10)
            self.assertIn("consumer.py", [item["path"] for item in result["files"]])

            decision = cli("decide", "--signals", "{}", "--root", tmp,
                           "--changed", "target.py", "--symptom", "changed_entry failed")
            self.assertEqual(decision.returncode, 0, decision.stderr + decision.stdout)
            self.assertEqual(json.loads(decision.stdout)["context_depth"], "dependency")

    def test_decide_defaults_remain_unchanged_without_scout_targets(self):
        result = cli("decide", "--signals", '{"files": 1}')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["context_depth"], "target")

    def test_scout_command_rejects_outside_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make_repo(tmp)
            result = cli("scout", "--root", tmp, "--changed", "../outside.py")
            self.assertEqual(result.returncode, 1)
            self.assertIn("outside workspace", json.loads(result.stdout)["error"])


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

    def test_explain_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = self.make_session(tmp)
            result = cli("explain", "--session-dir", str(session), "--markdown", cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("## Gravitas Session: `s1`", result.stdout)
            self.assertIn("- [ ] **AC-1** (`PENDING`): login works", result.stdout)
            self.assertIn("### Evidence Deficit", result.stdout)
            self.assertIn("### Next Action\nrun tests", result.stdout)

    def test_explain_markdown_sanitized_and_passed_formatting(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = self.make_session(tmp)
            (session / "contract.json").write_text(json.dumps({
                "mode": "fix",
                "objective": "fix `auth`\nflow",
                "acceptance_criteria": [{"id": "AC-1", "statement": "login `works`"}],
                "allowed_write_scope": ["src/"],
            }))
            result = cli("explain", "--session-dir", str(session), "--markdown", cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("- **Objective:** fix 'auth' flow", result.stdout)
            self.assertIn("- [ ] **AC-1** (`PENDING`): login 'works'", result.stdout)

        import gravitas_cli
        rendered = gravitas_cli._format_explain_markdown(
            {"session": "s1", "mode": "fix", "phase": "verify", "objective": "done"},
            {"AC-1": {"status": "PASS", "statement": "login works"}},
            [],
        )
        self.assertIn("- [x] **AC-1** (`PASS`): login works", rendered)
        self.assertIn("No evidence deficit. Ready for the completion gate.", rendered)

    def test_explain_json_and_markdown_mutually_exclusive(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = self.make_session(tmp)
            result = cli("explain", "--session-dir", str(session), "--json", "--markdown", cwd=ROOT)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("not allowed with argument", result.stderr)

    def test_explain_out_writes_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = self.make_session(tmp)
            out_file = Path(tmp) / "reports" / "session.md"
            result = cli(
                "explain", "--session-dir", str(session), "--markdown", "--out", str(out_file),
                cwd=ROOT,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(out_file.is_file())
            self.assertEqual(out_file.read_text(encoding="utf-8").strip(), result.stdout.strip())

    def test_status_table_empty_and_with_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = cli("status", "--root", tmp, "--table", cwd=ROOT)
            self.assertEqual(empty.returncode, 0, empty.stderr)
            self.assertIn("No Gravitas sessions found.", empty.stdout)

            self.make_session(tmp)
            table = cli("status", "--root", tmp, "--table", cwd=ROOT)
            self.assertEqual(table.returncode, 0, table.stderr)
            self.assertIn("SESSION", table.stdout)
            self.assertIn("s1", table.stdout)
            self.assertIn("fix login", table.stdout)

    def test_init_claude_code_and_stack_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "Cargo.toml").write_text("[package]\nname = \"demo\"\n", encoding="utf-8")
            (project / "go.mod").write_text("module example.com/demo\n", encoding="utf-8")
            (project / ".claude").mkdir()
            (project / ".claude" / "settings.json").write_text('{"theme": "dark"}\n', encoding="utf-8")

            first = cli("init", "--host", "claude-code", "--root", tmp, cwd=ROOT)
            self.assertEqual(first.returncode, 0, first.stderr)
            data = json.loads(first.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["host"], "claude-code")
            self.assertEqual(data["detected_stack_skills"], ["gravitas-rust", "gravitas-go"])
            self.assertTrue((project / ".claude" / "skills" / "gravitas-rust" / "SKILL.md").is_file())
            self.assertTrue((project / ".claude" / "skills" / "gravitas-go" / "SKILL.md").is_file())
            merged = json.loads((project / ".claude" / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(merged["theme"], "dark")
            self.assertIn("hooks", merged)
            self.assertIn("GRAVITAS-CLAUDE-START", (project / "CLAUDE.md").read_text(encoding="utf-8"))

            second = cli("init", "--host", "auto", "--root", tmp, cwd=ROOT)
            self.assertEqual(second.returncode, 0, second.stderr)
            second_data = json.loads(second.stdout)
            self.assertEqual(second_data["hosts"], ["claude-code"])
            self.assertEqual(second_data["results"][0]["installed"], [])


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
            (base / "contract.json").write_text(json.dumps({"mode": ["malformed"]}))
            result = cli("migrate", "--root", tmp, cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertTrue(output["issues"])

    def test_safe_legacy_validator_command_migrated_to_argv(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / ".gravitas" / "sessions" / "old"
            base.mkdir(parents=True)
            path = base / "contract.json"
            path.write_text(json.dumps({
                "mode": "implement", "objective": "x",
                "acceptance_criteria": [{"id": "AC-1", "statement": "y"}],
                "validators": [{"id": "VAL-001", "command": "python -c \"print('hello world')\""}],
            }))

            result = cli("migrate", "--root", tmp, cwd=ROOT)

            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            contract = json.loads(path.read_text())
            self.assertEqual(contract["validators"][0]["command"], [
                "python", "-c", "print('hello world')",
            ])
            self.assertEqual(output["migrated"][0]["changes"], [
                {"validator_command": "VAL-001: string -> argv"},
            ])
            self.assertFalse(output["issues"])

    def test_legacy_shell_command_reported_without_rewriting_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / ".gravitas" / "sessions" / "old"
            base.mkdir(parents=True)
            path = base / "contract.json"
            original = json.dumps({
                "mode": "implement", "objective": "x",
                "acceptance_criteria": [{"id": "AC-1", "statement": "y"}],
                "validators": [{"id": "VAL-001", "command": "pytest -q && echo done"}],
            })
            path.write_text(original)

            result = cli("migrate", "--root", tmp, cwd=ROOT)

            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertEqual(path.read_text(), original)
            self.assertFalse(output["migrated"])
            self.assertIn("shell operators", output["issues"][0]["issue"])

    def test_legacy_shell_expansion_reported_without_rewriting_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / ".gravitas" / "sessions" / "old"
            base.mkdir(parents=True)
            path = base / "contract.json"
            original = json.dumps({
                "mode": "implement", "objective": "x",
                "acceptance_criteria": [{"id": "AC-1", "statement": "y"}],
                "validators": [{"id": "VAL-001", "command": "pytest $TEST_ARGS"}],
            })
            path.write_text(original)

            result = cli("migrate", "--root", tmp, cwd=ROOT)

            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertEqual(path.read_text(), original)
            self.assertFalse(output["migrated"])
            self.assertIn("shell expansion", output["issues"][0]["issue"])

    def test_legacy_windows_path_reported_without_rewriting_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / ".gravitas" / "sessions" / "old"
            base.mkdir(parents=True)
            path = base / "contract.json"
            original = json.dumps({
                "mode": "implement", "objective": "x",
                "acceptance_criteria": [{"id": "AC-1", "statement": "y"}],
                "validators": [{"id": "VAL-001", "command": r"python C:\tests\test.py"}],
            })
            path.write_text(original)

            result = cli("migrate", "--root", tmp, cwd=ROOT)

            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertEqual(path.read_text(), original)
            self.assertFalse(output["migrated"])
            self.assertIn("escaping", output["issues"][0]["issue"])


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
        for key in ("adapters", "project_opencode_contract", "project_opencode_skill",
                    "project_opencode_plugin_matches_source"):
            self.assertIn(key, checks)
        self.assertTrue(checks["adapters"])
        self.assertIsNone(checks["project_opencode_plugin_matches_source"])

    def test_doctor_warns_when_installed_opencode_shim_is_stale(self):
        import argparse
        import gravitas_cli
        from gravitas_init import init_opencode

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            self.assertTrue(init_opencode(project, source_root=ROOT,
                                          opencode_version="opencode v2.2.5")["ok"])
            with redirect_stdout(io.StringIO()) as out, \
                    patch.object(gravitas_cli, "_probe_cli_version", side_effect=[
                        {"available": False, "version": None, "probe": "not_found"},
                        {"available": True, "version": "opencode v2.2.5", "probe": "ok"},
                    ]), \
                    patch.object(gravitas_cli, "_antigravity_plugin_inventory", return_value={
                        "status": "unavailable", "plugins": [],
                    }), \
                    patch.object(gravitas_cli.shutil, "which", return_value="/fake/gravitas"):
                self.assertEqual(gravitas_cli.cmd_doctor(argparse.Namespace(root=tmp)), 0)
            self.assertTrue(json.loads(out.getvalue())["project_opencode_plugin_matches_source"])
            self.assertEqual(json.loads(out.getvalue())["project_opencode_plugin_api"], "v2")

            installed = project / ".opencode" / "plugins" / "gravitas.js"
            installed.write_text(installed.read_text(encoding="utf-8") + "// local copy\n",
                                 encoding="utf-8")
            with redirect_stdout(io.StringIO()) as out, \
                    patch.object(gravitas_cli, "_probe_cli_version", side_effect=[
                        {"available": False, "version": None, "probe": "not_found"},
                        {"available": True, "version": "opencode v2.2.5", "probe": "ok"},
                    ]), \
                    patch.object(gravitas_cli, "_antigravity_plugin_inventory", return_value={
                        "status": "unavailable", "plugins": [],
                    }), \
                    patch.object(gravitas_cli.shutil, "which", return_value="/fake/gravitas"):
                self.assertEqual(gravitas_cli.cmd_doctor(argparse.Namespace(root=tmp)), 0)
            result = json.loads(out.getvalue())
            self.assertFalse(result["project_opencode_plugin_matches_source"])
            self.assertFalse(result["hosts"]["opencode"]["project_components"]["guard_plugin_matches_source"])
            stale = [item for item in result["actions"] if item["code"] == "opencode_plugin_stale"]
            self.assertEqual(len(stale), 1)
            self.assertIn("preserves existing files", stale[0]["action"])

    def test_doctor_reports_host_versions_and_disabled_native_plugin(self):
        import argparse
        import gravitas_cli
        inventory = {"status": "available", "plugins": [{
            "name": "gravitas-native", "enabled": False, "source": "antigravity",
            "skills": ["gravitas"], "agent_count": 3, "hook_count": 1,
        }]}
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out, \
                patch.object(gravitas_cli, "_probe_cli_version", side_effect=[
                    {"available": True, "version": "agy 1.4.9", "probe": "ok"},
                    {"available": True, "version": "opencode v2.2.5", "probe": "ok"},
                ]), \
                patch.object(gravitas_cli, "_antigravity_plugin_inventory", return_value=inventory), \
                patch.object(gravitas_cli.shutil, "which", return_value="/fake/gravitas"):
            self.assertEqual(gravitas_cli.cmd_doctor(argparse.Namespace(root=tmp)), 0)
        result = json.loads(out.getvalue())
        self.assertEqual(result["project_root"], str(Path(tmp).resolve()))
        self.assertEqual(result["hosts"]["antigravity"]["cli"]["version"], "agy 1.4.9")
        self.assertEqual(result["hosts"]["opencode"]["cli"]["version"], "opencode v2.2.5")
        self.assertFalse(result["enabled_capabilities"]["antigravity_native_hooks"])
        self.assertIn("antigravity_plugin_disabled", [item["code"] for item in result["actions"]])

    def test_doctor_marks_unavailable_plugin_inventory_as_unknown(self):
        import argparse
        import gravitas_cli
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out, \
                patch.object(gravitas_cli, "_probe_cli_version", return_value={
                    "available": True, "version": "agy 1.4.9", "probe": "ok",
                }), \
                patch.object(gravitas_cli, "_antigravity_plugin_inventory", return_value={
                    "status": "unavailable", "plugins": [],
                }), \
                patch.object(gravitas_cli.shutil, "which", return_value=None):
            self.assertEqual(gravitas_cli.cmd_doctor(argparse.Namespace(root=tmp)), 0)
        result = json.loads(out.getvalue())
        self.assertIsNone(result["enabled_capabilities"]["antigravity_native_plugin_installed"])
        self.assertIsNone(result["enabled_capabilities"]["antigravity_native_hooks"])
        self.assertIn("antigravity_plugin_state_unknown", [item["code"] for item in result["actions"]])

    def test_host_version_probe_uses_isolated_config_directories(self):
        import gravitas_cli
        completed = subprocess.CompletedProcess(["opencode", "--version"], 0,
                                                stdout="opencode v2.2.5\n", stderr="")
        with patch.object(gravitas_cli.shutil, "which", return_value="/fake/opencode"), \
                patch.object(gravitas_cli.subprocess, "run", return_value=completed) as run:
            info = gravitas_cli._probe_cli_version("opencode")
        self.assertEqual(info, {"available": True, "version": "opencode v2.2.5", "probe": "ok"})
        probe_env = run.call_args.kwargs["env"]
        self.assertNotEqual(probe_env["HOME"], str(Path.home()))
        self.assertIn("XDG_DATA_HOME", probe_env)

    def test_host_version_probe_reports_timeout_without_failing_doctor(self):
        import gravitas_cli
        with patch.object(gravitas_cli.shutil, "which", return_value="/fake/opencode"), \
                patch.object(gravitas_cli.subprocess, "run", side_effect=subprocess.TimeoutExpired("opencode", 5)):
            info = gravitas_cli._probe_cli_version("opencode")
        self.assertEqual(info, {"available": True, "version": None, "probe": "timeout"})

    def test_doctor_cli_accepts_an_external_project_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = cli("doctor", "--root", tmp, cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["project_root"], str(Path(tmp).resolve()))
            self.assertIn("actions", report)

    def test_jsonc_permission_profile_is_reported_as_unknown(self):
        import gravitas_cli
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "opencode.jsonc").write_text("{/* user comments */}", encoding="utf-8")
            self.assertIsNone(gravitas_cli._opencode_permission_profile(root))
            (root / "opencode.json").write_text(json.dumps({"permission": {"bash": "ask"}}), encoding="utf-8")
            self.assertTrue(gravitas_cli._opencode_permission_profile(root))

    def test_plugin_inventory_omits_private_install_paths(self):
        import gravitas_cli
        completed = subprocess.CompletedProcess(["agy", "plugin", "list", "--json"], 0,
                                                stdout=json.dumps([{
                                                    "name": "gravitas-native", "enabled": True,
                                                    "source": "antigravity", "path": "/Users/private/plugin",
                                                    "skills": ["gravitas"], "agents": ["review"],
                                                    "hooks": ["Stop"],
                                                }]), stderr="")
        with patch.object(gravitas_cli.shutil, "which", return_value="/fake/agy"), \
                patch.object(gravitas_cli.subprocess, "run", return_value=completed):
            inventory = gravitas_cli._antigravity_plugin_inventory(True)
        self.assertEqual(inventory["plugins"][0]["hook_count"], 1)
        self.assertNotIn("path", inventory["plugins"][0])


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


class UpdateCommandTests(unittest.TestCase):
    def test_installed_version_comes_from_gravitas_distribution(self):
        import argparse
        import gravitas_cli

        def installed_version(distribution):
            return {
                "gravitas-agent-runtime": "4.0.0",
                "gravitas": "99.0.0",
            }[distribution]

        with patch("importlib.metadata.version", side_effect=installed_version), \
             redirect_stdout(io.StringIO()) as output:
            result = gravitas_cli.cmd_update(argparse.Namespace(check=False))

        self.assertEqual(result, 0)
        self.assertEqual(json.loads(output.getvalue())["installed"], "4.0.0")

    def run_update(self, installed, *, check, response=None, error=None):
        import argparse
        import gravitas_cli

        args = argparse.Namespace(check=check)
        with patch("importlib.metadata.version", return_value=installed), \
             patch("urllib.request.urlopen") as urlopen, \
             redirect_stdout(io.StringIO()) as output:
            if response is not None:
                urlopen.return_value.__enter__.return_value.read.return_value = json.dumps(
                    response).encode()
            if error is not None:
                urlopen.side_effect = error
            result = gravitas_cli.cmd_update(args)
        return result, json.loads(output.getvalue()), urlopen

    def test_default_hint_does_not_recommend_the_reserved_pypi_name(self):
        result, output, urlopen = self.run_update("4.0.0", check=False)
        self.assertEqual(result, 0)
        self.assertIn("docs/install.md", output["hint"])
        self.assertNotIn("pip install", output["hint"])
        self.assertNotIn("PyPI", output["hint"])
        urlopen.assert_not_called()

    def test_check_uses_this_repository_latest_stable_github_release(self):
        result, output, urlopen = self.run_update(
            "4.0.0", check=True, response={"tag_name": "v5.0.0"})
        self.assertEqual(result, 0)
        self.assertEqual(output["latest"], "5.0.0")
        self.assertTrue(output["update_available"])
        urlopen.assert_called_once_with(
            "https://api.github.com/repos/udaysharmadev/Gravitas/releases/latest",
            timeout=10,
        )

    def test_installed_version_newer_than_release_is_not_an_update(self):
        result, output, _ = self.run_update(
            "5.0.1", check=True, response={"tag_name": "v5.0.0"})
        self.assertEqual(result, 0)
        self.assertFalse(output["update_available"])

    def test_missing_stable_release_does_not_fall_back_to_pypi(self):
        import urllib.error

        error = urllib.error.HTTPError(
            "https://api.github.com/repos/udaysharmadev/Gravitas/releases/latest",
            404, "Not Found", {}, None)
        result, output, urlopen = self.run_update(
            "4.0.0", check=True, error=error)
        self.assertEqual(result, 0)
        self.assertIsNone(output["latest"])
        self.assertFalse(output["update_available"])
        self.assertIn("No stable GitHub Release", output["reason"])
        self.assertEqual(urlopen.call_count, 1)

    def test_malformed_release_document_is_unknown_instead_of_crashing(self):
        result, output, _ = self.run_update("4.0.0", check=True, response=[])
        self.assertEqual(result, 0)
        self.assertEqual(output["latest"], "unknown")
        self.assertIsNone(output["update_available"])
        self.assertIn("not a JSON object", output["reason"])

    def test_offline_check_is_unknown_instead_of_a_false_update(self):
        result, output, _ = self.run_update(
            "4.0.0", check=True, error=OSError("offline"))
        self.assertEqual(result, 0)
        self.assertEqual(output["latest"], "unknown")
        self.assertIsNone(output["update_available"])
        self.assertIn("offline or unreachable", output["reason"])


if __name__ == "__main__":
    unittest.main()
