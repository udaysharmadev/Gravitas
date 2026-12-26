"""Check the checkout's Antigravity hook and subagent contracts.

Set GRAVITAS_SCRIPTS_DIR to test a specific installation instead.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

CHECKOUT_SCRIPTS = Path(__file__).resolve().parents[1] / "plugins" / "gravitas-antigravity" / "scripts"


def _scripts_dir() -> Path:
    # Resolve before subprocesses switch to their temporary workspaces.
    return Path(os.environ.get("GRAVITAS_SCRIPTS_DIR") or CHECKOUT_SCRIPTS).expanduser().resolve()


SCRIPTS = _scripts_dir()


@contextmanager
def _plugin_imports(directory: Path):
    # Hook scripts use bare sibling imports. Isolate those names from other suites.
    names = {path.stem for path in directory.glob("*.py")}
    saved = {name: sys.modules.pop(name) for name in names if name in sys.modules}
    with patch.object(sys, "path", [str(directory), *sys.path]):
        try:
            yield
        finally:
            for name in names:
                sys.modules.pop(name, None)
            sys.modules.update(saved)


class PluginDiscoveryTests(unittest.TestCase):
    def test_checkout_default_and_relative_override(self):
        with patch.dict(os.environ, {"GRAVITAS_SCRIPTS_DIR": ""}):
            self.assertEqual(_scripts_dir(), CHECKOUT_SCRIPTS.resolve())
            os.environ["GRAVITAS_SCRIPTS_DIR"] = "plugin/scripts"
            self.assertEqual(_scripts_dir(), (Path.cwd() / "plugin/scripts").resolve())

    def test_plugin_imports_restore_cached_modules_and_search_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp)
            (scripts / "session_context.py").write_text("version = 2", encoding="utf-8")
            original_path = sys.path.copy()
            cached = object()
            with patch.dict(sys.modules, {"session_context": cached}):
                with _plugin_imports(scripts):
                    import session_context
                    self.assertEqual(session_context.version, 2)
                self.assertIs(sys.modules["session_context"], cached)
                self.assertEqual(sys.path, original_path)


def validate_session_start_response(output: object) -> None:
    """Enforce Antigravity SessionStartHookResult protojson schema."""
    if not isinstance(output, dict):
        raise ValueError("SessionStart output must be a JSON object")
    unknown = set(output.keys()) - {"injectSteps"}
    if unknown:
        raise ValueError(f"Unknown SessionStart output field(s): {sorted(unknown)}")
    steps = output.get("injectSteps", [])
    if not isinstance(steps, list):
        raise ValueError("injectSteps must be a list")
    allowed_step_keys = {"systemMessage", "userMessage", "ephemeralMessage", "errorMessage"}
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("injectSteps entries must be JSON objects")
        bad = set(step.keys()) - allowed_step_keys
        if bad:
            raise ValueError(f"Unknown injectSteps entry field(s): {sorted(bad)}")
        if len(step) != 1:
            raise ValueError("injectSteps entry must set exactly one step oneof field")
        if "systemMessage" in step:
            msg = step["systemMessage"]
            if not isinstance(msg, dict) or not isinstance(msg.get("systemMessage"), str):
                raise ValueError("systemMessage step must be {'systemMessage': str}")
            bad_msg = set(msg.keys()) - {"systemMessage", "metadata"}
            if bad_msg:
                raise ValueError(f"Unknown systemMessage field(s): {sorted(bad_msg)}")
        elif "errorMessage" in step:
            msg = step["errorMessage"]
            if not isinstance(msg, dict) or not isinstance(msg.get("userMessage"), str):
                raise ValueError("errorMessage step must be {'userMessage': str}")
        elif "userMessage" in step and not isinstance(step["userMessage"], str):
            raise ValueError("userMessage step must be a string")
        elif "ephemeralMessage" in step and not isinstance(step["ephemeralMessage"], str):
            raise ValueError("ephemeralMessage step must be a string")


def validate_stop_response(output: object) -> None:
    """Enforce Antigravity StopHookResult protojson schema."""
    if not isinstance(output, dict):
        raise ValueError("Stop output must be a JSON object")
    unknown = set(output.keys()) - {"decision", "reason"}
    if unknown:
        raise ValueError(f"Unknown Stop output field(s): {sorted(unknown)}")
    decision = output.get("decision")
    if not isinstance(decision, str) or not decision:
        raise ValueError("Stop output requires non-empty string 'decision'")
    if "reason" in output and not isinstance(output["reason"], str):
        raise ValueError("Stop output 'reason' must be a string")


def run_plugin_script(name: str, raw_stdin: str, cwd: Path, *, home_root: Path) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    isolated_home = str(home_root / ".test-user-home")
    env["HOME"] = isolated_home
    if os.name == "nt":
        env["USERPROFILE"] = isolated_home
    return subprocess.run(
        [sys.executable, str(SCRIPTS / name)],
        input=raw_stdin,
        text=True,
        capture_output=True,
        cwd=cwd,
        env=env,
        check=False,
    )


def run_plugin_cli(name: str, *args: str, cwd: Path, home_root: Path) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    isolated_home = str(home_root / ".test-user-home")
    env["HOME"] = isolated_home
    if os.name == "nt":
        env["USERPROFILE"] = isolated_home
    return subprocess.run(
        [sys.executable, str(SCRIPTS / name), *args],
        text=True,
        capture_output=True,
        cwd=cwd,
        env=env,
        check=False,
    )


class NativePluginCompatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not SCRIPTS.is_dir():
            raise FileNotFoundError(f"Missing native plugin scripts directory: {SCRIPTS}")
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        stack.enter_context(_plugin_imports(SCRIPTS))

    def _init_formal_session(self, workspace: Path, conv_id: str, task_id: str, contract: dict) -> Path:
        res = run_plugin_cli(
            "init_session.py",
            "--task-id", task_id,
            "--conversation-id", conv_id,
            "--contract-json", json.dumps(contract),
            cwd=workspace,
            home_root=workspace,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        return workspace / json.loads(res.stdout)["session_dir"]

    def test_valid_session_start_response_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace, plugin = root / "ws", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            payload = {
                "conversationId": "conv-valid-start",
                "workspacePaths": [str(workspace)],
                "lastUserInput": "Inspect the codebase and explain.",
                "hookEventName": "SessionStart",
            }
            res = run_plugin_script("session_start.py", json.dumps(payload), plugin, home_root=workspace)
            self.assertEqual(res.returncode, 0, res.stderr)
            output = json.loads(res.stdout)
            validate_session_start_response(output)
            step = output["injectSteps"][0]
            self.assertIn("systemMessage", step)
            self.assertIn("UNVERIFIED", step["systemMessage"]["systemMessage"])
            self.assertNotIn("type", step)

    def test_invalid_session_start_response_rejected_and_malformed_input_safe(self):
        invalid_legacy = {"injectSteps": [{"type": "text", "text": "unsupported"}]}
        with self.assertRaisesRegex(ValueError, "Unknown injectSteps entry field"):
            validate_session_start_response(invalid_legacy)
        with self.assertRaisesRegex(ValueError, "Unknown SessionStart output field"):
            validate_session_start_response({"additionalContext": "unsupported"})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace, plugin = root / "ws", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            for bad_stdin in ("{not-json", json.dumps({"conversationId": "c1", "workspacePaths": ["relative/dir"]})):
                res = run_plugin_script("session_start.py", bad_stdin, plugin, home_root=workspace)
                self.assertEqual(res.returncode, 0, res.stderr)
                output = json.loads(res.stdout)
                self.assertEqual(output, {})
                validate_session_start_response(output)

    def test_valid_stop_response_schema_and_unverified_provisional_completion(self):
        invalid_stop = {"decision": "allow", "unverified": True, "reason": "UNVERIFIED", "deficit": []}
        with self.assertRaisesRegex(ValueError, "Unknown Stop output field"):
            validate_stop_response(invalid_stop)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace, plugin = root / "ws", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            payload = {
                "conversationId": "conv-provisional-stop",
                "workspacePaths": [str(workspace)],
                "lastUserInput": "Check status",
                "fullyIdle": True,
            }
            start = run_plugin_script("session_start.py", json.dumps(payload), plugin, home_root=workspace)
            self.assertEqual(start.returncode, 0, start.stderr)

            stop = run_plugin_script("stop_gate.py", json.dumps(payload), plugin, home_root=workspace)
            self.assertEqual(stop.returncode, 0, stop.stderr)
            decision = json.loads(stop.stdout)
            validate_stop_response(decision)
            self.assertEqual(decision["decision"], "allow")
            self.assertIn("UNVERIFIED", decision["reason"])
            self.assertNotIn("unverified", decision)

            from session_context import conversation_key
            conv_key = conversation_key(payload)
            assert conv_key is not None
            gate_log = (workspace / ".gravitas" / "sessions" / conv_key / "stop_gate.log").read_text(encoding="utf-8")
            last_entry = json.loads(gate_log.strip().splitlines()[-1])
            self.assertEqual(last_entry["decision"], "allow-unverified")

    def test_unverified_uninitialized_and_circuit_breaker_stop_responses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace, plugin = root / "ws", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            uninit_payload = {
                "conversationId": "conv-never-started",
                "workspacePaths": [str(workspace)],
                "fullyIdle": True,
            }
            stop = run_plugin_script("stop_gate.py", json.dumps(uninit_payload), plugin, home_root=workspace)
            self.assertEqual(stop.returncode, 0, stop.stderr)
            decision = json.loads(stop.stdout)
            validate_stop_response(decision)
            self.assertEqual(decision["decision"], "allow")
            self.assertIn("UNVERIFIED", decision["reason"])

            contract = {
                "mode": "implement",
                "objective": "require validator",
                "allowed_write_scope": [str(workspace)],
                "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
                "validators": [{"id": "unit", "command": [sys.executable, "-c", "pass"], "criterion_ids": ["AC1"]}],
                "required_validators": ["unit"],
            }
            self._init_formal_session(workspace, "conv-cb", "task-cb", contract)
            cb_payload = {"conversationId": "conv-cb", "workspacePaths": [str(workspace)], "fullyIdle": True}
            decisions = []
            for _ in range(4):
                res = run_plugin_script("stop_gate.py", json.dumps(cb_payload), plugin, home_root=workspace)
                self.assertEqual(res.returncode, 0, res.stderr)
                parsed = json.loads(res.stdout)
                validate_stop_response(parsed)
                decisions.append(parsed)
            self.assertEqual([d["decision"] for d in decisions], ["continue", "continue", "continue", "allow"])
            self.assertIn("UNVERIFIED", decisions[3]["reason"])
            self.assertNotIn("unverified", decisions[3])
            self.assertNotIn("deficit", decisions[3])

    def test_verified_completion_requires_validator_and_emits_clean_allow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace, plugin = root / "ws", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            cmd = [sys.executable, "-c", "pass"]
            contract = {
                "mode": "implement",
                "objective": "verify AC1",
                "allowed_write_scope": [str(workspace)],
                "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
                "validators": [{"id": "unit", "command": cmd, "criterion_ids": ["AC1"]}],
                "required_validators": ["unit"],
            }
            session = self._init_formal_session(workspace, "conv-verified", "task-verified", contract)
            payload = {"conversationId": "conv-verified", "workspacePaths": [str(workspace)], "fullyIdle": True}

            blocked = json.loads(run_plugin_script("stop_gate.py", json.dumps(payload), plugin, home_root=workspace).stdout)
            validate_stop_response(blocked)
            self.assertEqual(blocked["decision"], "continue")

            val = run_plugin_cli(
                "validator_runner.py",
                "--session-dir", str(session),
                "--validator-id", "unit",
                "--criterion-id", "AC1",
                "--", *cmd,
                cwd=workspace,
                home_root=workspace,
            )
            self.assertEqual(val.returncode, 0, val.stderr)

            allowed = json.loads(run_plugin_script("stop_gate.py", json.dumps(payload), plugin, home_root=workspace).stdout)
            validate_stop_response(allowed)
            self.assertEqual(allowed, {"decision": "allow"})

    def test_malformed_child_session_payload_creates_no_false_evidence(self):
        import child_session

        malformed_cases = [
            None,
            "not-a-dict",
            [],
            {},
            {"Model": "inherit", "Workspace": "inherit"},
            {"TypeName": "investigator", "Role": "Reader"},
            {"Prompt": "Missing identity"},
            {"TypeName": "investigator", "Role": "Reader", "Prompt": ""},
            {"TypeName": "investigator", "Role": "Reader", "Prompt": 123},
            {"TypeName": 123, "Role": "Reader", "Prompt": "Valid prompt"},
            {"TypeName": "investigator", "Role": ["Reader"], "Prompt": "Valid prompt"},
            {"TypeName": "investigator", "Role": "Reader", "Prompt": "Valid prompt", "Model": 99},
            {"TypeName": "investigator", "Role": "Reader", "Prompt": "Valid prompt", "Workspace": {}},
            {"Subagents": "not-json"},
            {"Subagents": [{"Role": "coder", "Prompt": 456}]},
        ]
        for args in malformed_cases:
            with self.subTest(args=args):
                self.assertEqual(child_session.subagent_specs(args), [])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace, plugin = root / "ws", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            contract = {
                "mode": "implement",
                "objective": "parent",
                "allowed_write_scope": [str(workspace)],
                "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
                "validators": [{"id": "unit", "command": [sys.executable, "-c", "pass"], "criterion_ids": ["AC1"]}],
                "required_validators": ["unit"],
            }
            parent = self._init_formal_session(workspace, "parent-malformed", "task-mal", contract)
            spawn = {
                "conversationId": "parent-malformed",
                "workspacePaths": [str(workspace)],
                "toolCall": {
                    "name": "invoke_subagent",
                    "args": {"TypeName": "investigator", "Role": "Reader", "Prompt": 123},
                },
            }
            res = run_plugin_script("pre_tool.py", json.dumps(spawn), plugin, home_root=workspace)
            self.assertEqual(res.returncode, 0, res.stderr)
            decision = json.loads(res.stdout)
            self.assertEqual(decision["decision"], "allow")
            self.assertNotIn("overwrite", decision)
            self.assertFalse((workspace / ".gravitas" / "pending-children").exists())
            parent_state = json.loads((parent / "state.json").read_text(encoding="utf-8"))
            self.assertFalse(parent_state.get("child_sessions"))

    def test_valid_top_level_child_session_payload_and_registration(self):
        import child_session

        args = {
            "TypeName": "investigator",
            "Role": "Codebase Mapper",
            "Prompt": "Map module dependencies",
            "Model": "inherit",
            "Workspace": "inherit",
        }
        specs = child_session.subagent_specs(args)
        self.assertEqual(len(specs), 1)
        self.assertTrue(child_session.is_advisory_spec(specs[0]))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace, plugin = root / "ws", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            contract = {
                "mode": "implement",
                "objective": "parent",
                "allowed_write_scope": [str(workspace)],
                "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
                "validators": [{"id": "unit", "command": [sys.executable, "-c", "pass"], "criterion_ids": ["AC1"]}],
                "required_validators": ["unit"],
            }
            parent = self._init_formal_session(workspace, "parent-valid", "task-valid", contract)
            spawn = {
                "conversationId": "parent-valid",
                "workspacePaths": [str(workspace)],
                "toolCall": {"name": "invoke_subagent", "args": args},
            }
            pre = run_plugin_script("pre_tool.py", json.dumps(spawn), plugin, home_root=workspace)
            self.assertEqual(pre.returncode, 0, pre.stderr)
            decision = json.loads(pre.stdout)
            self.assertEqual(decision["decision"], "allow")
            self.assertIn("Prompt", decision["overwrite"])
            self.assertNotIn("Subagents", decision["overwrite"])
            injected_prompt = decision["overwrite"]["Prompt"]
            self.assertIn("[GRAVITAS-CHILD:", injected_prompt)

            child_payload = {
                "conversationId": "child-conv-1",
                "workspacePaths": [str(workspace)],
                "lastUserInput": injected_prompt,
            }
            start = run_plugin_script("session_start.py", json.dumps(child_payload), plugin, home_root=workspace)
            self.assertEqual(start.returncode, 0, start.stderr)
            start_out = json.loads(start.stdout)
            validate_session_start_response(start_out)
            self.assertEqual(start_out, {})

            from session_context import conversation_key
            child_key = conversation_key(child_payload)
            assert child_key is not None
            child_dir = workspace / ".gravitas" / "sessions" / child_key
            child_contract = json.loads((child_dir / "contract.json").read_text(encoding="utf-8"))
            self.assertEqual(child_contract["parent_session"], parent.name)
            self.assertEqual(child_contract["mode"], "research")
            self.assertTrue(child_contract["advisory"])
            self.assertEqual(child_contract["role"], "Codebase Mapper")
            self.assertEqual(child_contract["type_name"], "investigator")
            self.assertEqual(child_contract["model"], "inherit")
            self.assertEqual(child_contract["workspace"], "inherit")

            parent_state = json.loads((parent / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(len(parent_state["child_sessions"]), 1)
            self.assertEqual(parent_state["child_sessions"][0]["key"], child_key)
            self.assertEqual(parent_state["child_sessions"][0]["status"], "incomplete")

            # Investigator child is read-only: write is denied, parent Stop blocks while incomplete.
            child_write = run_plugin_script(
                "pre_tool.py",
                json.dumps({**child_payload, "stepIdx": 1, "toolCall": {"name": "write_to_file", "args": {"TargetFile": "x.py"}}}),
                plugin,
                home_root=workspace,
            )
            self.assertEqual(json.loads(child_write.stdout)["decision"], "deny")

            parent_blocked = json.loads(
                run_plugin_script(
                    "stop_gate.py",
                    json.dumps({"conversationId": "parent-valid", "workspacePaths": [str(workspace)], "fullyIdle": True}),
                    plugin,
                    home_root=workspace,
                ).stdout
            )
            validate_stop_response(parent_blocked)
            self.assertEqual(parent_blocked["decision"], "continue")

            # Child completes handoff cleanly on Stop, then parent runs unit validator and completes.
            child_stop = json.loads(
                run_plugin_script(
                    "stop_gate.py",
                    json.dumps({**child_payload, "fullyIdle": True}),
                    plugin,
                    home_root=workspace,
                ).stdout
            )
            validate_stop_response(child_stop)
            self.assertEqual(child_stop, {"decision": "allow"})
            parent_state_after = json.loads((parent / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(parent_state_after["child_sessions"][0]["status"], "complete")

            val_parent = run_plugin_cli(
                "validator_runner.py",
                "--session-dir", str(parent),
                "--validator-id", "unit",
                "--criterion-id", "AC1",
                "--", sys.executable, "-c", "pass",
                cwd=workspace,
                home_root=workspace,
            )
            self.assertEqual(val_parent.returncode, 0, val_parent.stderr)
            parent_done = json.loads(
                run_plugin_script(
                    "stop_gate.py",
                    json.dumps({"conversationId": "parent-valid", "workspacePaths": [str(workspace)], "fullyIdle": True}),
                    plugin,
                    home_root=workspace,
                ).stdout
            )
            validate_stop_response(parent_done)
            self.assertEqual(parent_done, {"decision": "allow"})

    def test_provisional_session_delegation_denial(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace, plugin = root / "ws", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            start_payload = {
                "conversationId": "prov-parent",
                "workspacePaths": [str(workspace)],
                "lastUserInput": "Fix bug",
            }
            run_plugin_script("session_start.py", json.dumps(start_payload), plugin, home_root=workspace)
            spawn = {
                **start_payload,
                "toolCall": {
                    "name": "invoke_subagent",
                    "args": {
                        "TypeName": "investigator",
                        "Role": "Codebase Researcher",
                        "Prompt": "Inspect repo",
                        "Model": "inherit",
                        "Workspace": "inherit",
                    },
                },
            }
            pre = run_plugin_script("pre_tool.py", json.dumps(spawn), plugin, home_root=workspace)
            self.assertEqual(pre.returncode, 0, pre.stderr)
            decision = json.loads(pre.stdout)
            self.assertEqual(decision["decision"], "deny")
            self.assertIn("provisional", decision["reason"].lower())
            self.assertFalse((workspace / ".gravitas" / "pending-children").exists())

    def test_formal_contract_delegation_and_handoff_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace, plugin = root / "ws", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            cmd = [sys.executable, "-c", "pass"]
            contract = {
                "mode": "implement",
                "objective": "parent formal",
                "allowed_write_scope": [str(workspace)],
                "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
                "validators": [{"id": "unit", "command": cmd, "criterion_ids": ["AC1"]}],
                "required_validators": ["unit"],
            }
            parent = self._init_formal_session(workspace, "formal-parent", "task-formal", contract)
            spawn = {
                "conversationId": "formal-parent",
                "workspacePaths": [str(workspace)],
                "toolCall": {
                    "name": "invoke_subagent",
                    "args": {
                        "TypeName": "self",
                        "Role": "Implementation Worker",
                        "Prompt": "Implement AC1",
                        "Model": "pro",
                        "Workspace": "inherit",
                    },
                },
            }
            pre = json.loads(run_plugin_script("pre_tool.py", json.dumps(spawn), plugin, home_root=workspace).stdout)
            self.assertEqual(pre["decision"], "allow")
            child_prompt = pre["overwrite"]["Prompt"]

            child_payload = {
                "conversationId": "formal-child",
                "workspacePaths": [str(workspace)],
                "lastUserInput": child_prompt,
            }
            self.assertEqual(
                json.loads(run_plugin_script("session_start.py", json.dumps(child_payload), plugin, home_root=workspace).stdout),
                {},
            )
            from session_context import conversation_key
            child_key = conversation_key(child_payload)
            assert child_key is not None
            child_dir = workspace / ".gravitas" / "sessions" / child_key
            child_contract = json.loads((child_dir / "contract.json").read_text(encoding="utf-8"))
            self.assertEqual(child_contract["mode"], "implement")
            self.assertEqual(child_contract["delegation"], "implementation")
            self.assertEqual(child_contract["type_name"], "self")
            self.assertEqual(child_contract["model"], "pro")

            # Parent stop gate blocks while child is incomplete.
            parent_stop_blocked = json.loads(
                run_plugin_script(
                    "stop_gate.py",
                    json.dumps({"conversationId": "formal-parent", "workspacePaths": [str(workspace)], "fullyIdle": True}),
                    plugin,
                    home_root=workspace,
                ).stdout
            )
            validate_stop_response(parent_stop_blocked)
            self.assertEqual(parent_stop_blocked["decision"], "continue")

            # Child runs its owned validator and hands off cleanly at Stop.
            val_child = run_plugin_cli(
                "validator_runner.py",
                "--session-dir", str(child_dir),
                "--validator-id", "unit",
                "--criterion-id", "AC1",
                "--", *cmd,
                cwd=workspace,
                home_root=workspace,
            )
            self.assertEqual(val_child.returncode, 0, val_child.stderr)
            child_stop = json.loads(
                run_plugin_script(
                    "stop_gate.py",
                    json.dumps({**child_payload, "fullyIdle": True}),
                    plugin,
                    home_root=workspace,
                ).stdout
            )
            validate_stop_response(child_stop)
            self.assertEqual(child_stop, {"decision": "allow"})

            parent_state = json.loads((parent / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(parent_state["child_sessions"][0]["status"], "complete")

            # Parent still validates its own acceptance criterion before verified completion.
            val_parent = run_plugin_cli(
                "validator_runner.py",
                "--session-dir", str(parent),
                "--validator-id", "unit",
                "--criterion-id", "AC1",
                "--", *cmd,
                cwd=workspace,
                home_root=workspace,
            )
            self.assertEqual(val_parent.returncode, 0, val_parent.stderr)
            parent_stop_ok = json.loads(
                run_plugin_script(
                    "stop_gate.py",
                    json.dumps({"conversationId": "formal-parent", "workspacePaths": [str(workspace)], "fullyIdle": True}),
                    plugin,
                    home_root=workspace,
                ).stdout
            )
            validate_stop_response(parent_stop_ok)
            self.assertEqual(parent_stop_ok, {"decision": "allow"})

    def test_build_impact_graph_and_repo_index_avoid_redundant_rebuilds(self):
        import gravitas_repo
        import impact_graph

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            (root / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
            (root / "b.py").write_text("from a import alpha\n", encoding="utf-8")
            (root / "test_a.py").write_text("from a import alpha\n", encoding="utf-8")

            with patch.object(gravitas_repo, "get_index", wraps=gravitas_repo.get_index) as spy_get, \
                 patch.object(impact_graph, "get_index", side_effect=gravitas_repo.get_index) as spy_ig_get:
                graph, targets = impact_graph.build_impact_graph(root, ["a.py", "b.py", "test_a.py"])
                self.assertEqual(spy_ig_get.call_count, 1)
                self.assertIn("b.py", graph["a.py"]["callers"])
                self.assertIn("test_a.py", targets)

            with patch.object(gravitas_repo, "_attach_relations", wraps=gravitas_repo._attach_relations) as spy_attach, \
                 patch.object(gravitas_repo, "save_index", wraps=gravitas_repo.save_index) as spy_save:
                gravitas_repo.get_index(root, refresh=True)
                self.assertEqual(spy_attach.call_count, 0)
                self.assertEqual(spy_save.call_count, 0)

                (root / "c.py").write_text("from a import alpha\n", encoding="utf-8")
                updated = gravitas_repo.get_index(root, refresh=True)
                self.assertEqual(spy_attach.call_count, 1)
                self.assertEqual(spy_save.call_count, 1)
                self.assertIn("c.py", updated["files"]["a.py"]["callers"])


if __name__ == "__main__":
    unittest.main()
