"""Tests for the pre-execution /grill-me interview gate in init_session and pre_tool."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft7Validator

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import pre_tool
from gravitas_action import Action


def run_script(name: str, payload: dict | None = None, *args: str, cwd: Path, extra_env: dict | None = None):
    env = os.environ.copy()
    isolated_home = str(Path(cwd) / ".test-user-home")
    env["HOME"] = isolated_home
    if os.name == "nt":
        env["USERPROFILE"] = isolated_home
    env.pop("GRAVITAS_REQUIRE_INTERVIEW", None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(SCRIPTS / name), *args],
        input=json.dumps(payload) if payload is not None else None,
        text=True,
        capture_output=True,
        cwd=cwd,
        env=env,
        check=False,
    )


class ContractSchemaInterviewFieldsTests(unittest.TestCase):
    def setUp(self):
        schema = json.loads((ROOT / "schemas" / "contract.json").read_text(encoding="utf-8"))
        self.validator = Draft7Validator(schema)

    def _base_contract(self):
        return {
            "task_id": "interview-schema-1",
            "mode": "implement",
            "objective": "Validate interview schema properties",
            "acceptance_criteria": [{"id": "AC-001", "statement": "Works"}],
            "risk_level": "low",
            "budget_profile": "balanced",
            "allowed_write_scope": ["src/"],
            "validators": [{"id": "VAL-001", "command": ["pytest", "-q"]}],
            "required_validators": ["VAL-001"],
        }

    def test_accepts_boolean_interview_fields(self):
        for req in (True, False):
            for done in (True, False):
                contract = self._base_contract()
                contract["require_interview"] = req
                contract["interview_completed"] = done
                errors = list(self.validator.iter_errors(contract))
                self.assertEqual(errors, [], f"unexpected errors for req={req}, done={done}: {errors}")

    def test_rejects_non_boolean_interview_fields(self):
        for field in ("require_interview", "interview_completed"):
            contract = self._base_contract()
            contract[field] = "yes"
            errors = list(self.validator.iter_errors(contract))
            self.assertTrue(errors, f"expected schema error for non-boolean {field}")


class InitSessionInterviewFlagsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_legacy_init_omits_interview_fields_in_contract(self):
        result = run_script(
            "init_session.py",
            None,
            "--task-id",
            "legacy-task",
            "--contract-json",
            json.dumps({"mode": "implement", "objective": "legacy"}),
            cwd=self.cwd,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertFalse(output["require_interview"])
        self.assertIsNone(output["interview_completed"])
        contract = json.loads((self.cwd / output["session_dir"] / "contract.json").read_text(encoding="utf-8"))
        self.assertNotIn("require_interview", contract)
        self.assertNotIn("interview_completed", contract)

    def test_require_interview_sets_interview_completed_false_by_default(self):
        result = run_script(
            "init_session.py",
            None,
            "--task-id",
            "needs-interview",
            "--require-interview",
            "--contract-json",
            json.dumps({"mode": "implement", "objective": "gated task"}),
            cwd=self.cwd,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertTrue(output["require_interview"])
        self.assertIs(output["interview_completed"], False)
        contract = json.loads((self.cwd / output["session_dir"] / "contract.json").read_text(encoding="utf-8"))
        self.assertIs(contract["require_interview"], True)
        self.assertIs(contract["interview_completed"], False)

    def test_require_interview_with_interviewed_marks_completed(self):
        result = run_script(
            "init_session.py",
            None,
            "--task-id",
            "done-interview",
            "--require-interview",
            "--interviewed",
            "--contract-json",
            json.dumps({"mode": "implement", "objective": "aligned task"}),
            cwd=self.cwd,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertTrue(output["require_interview"])
        self.assertIs(output["interview_completed"], True)
        contract = json.loads((self.cwd / output["session_dir"] / "contract.json").read_text(encoding="utf-8"))
        self.assertIs(contract["require_interview"], True)
        self.assertIs(contract["interview_completed"], True)

    def test_rejects_non_boolean_interview_fields_in_contract(self):
        for bad in ({"require_interview": 1}, {"interview_completed": "true"}):
            payload = {"mode": "implement", "objective": "bad types", **bad}
            result = run_script(
                "init_session.py",
                None,
                "--task-id",
                "bad-bool",
                "--contract-json",
                json.dumps(payload),
                cwd=self.cwd,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("must be a boolean", result.stderr)


class PreToolInterviewGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def init_session(self, contract: dict, *extra_args: str, task_id: str = "task-1", conversation_id: str | None = None):
        args = ["--task-id", task_id, "--contract-json", json.dumps(contract), *extra_args]
        if conversation_id:
            args.extend(["--conversation-id", conversation_id])
        result = run_script("init_session.py", None, *args, cwd=self.cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.cwd / json.loads(result.stdout)["session_dir"]

    def run_pre_tool(
        self,
        tool_name: str,
        tool_args: dict,
        *,
        conversation_id: str | None = None,
        step_index: int | None = None,
        extra_env: dict | None = None,
    ):
        payload = {"toolCall": {"name": tool_name, "args": tool_args}}
        if conversation_id:
            payload["conversationId"] = conversation_id
        if step_index is not None:
            payload["stepIdx"] = step_index
        result = run_script("pre_tool.py", payload, cwd=self.cwd, extra_env=extra_env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_blocks_write_and_execute_when_require_interview_uncompleted(self):
        self.init_session(
            {"mode": "implement", "objective": "feature", "allowed_write_scope": ["new.py"]},
            "--require-interview",
        )
        write_res = self.run_pre_tool("write_to_file", {"TargetFile": "new.py"})
        self.assertEqual(write_res["decision"], "deny")
        self.assertIn("/grill-me", write_res["reason"])
        self.assertIn("--interviewed", write_res["reason"])

        exec_res = self.run_pre_tool("run_command", {"CommandLine": "pytest -q"})
        self.assertEqual(exec_res["decision"], "deny")
        self.assertIn("/grill-me", exec_res["reason"])

    def test_blocks_when_interview_completed_explicitly_false_without_require_flag(self):
        self.init_session(
            {
                "mode": "implement",
                "objective": "explicit false",
                "allowed_write_scope": ["new.py"],
                "interview_completed": False,
            }
        )
        write_res = self.run_pre_tool("write_to_file", {"TargetFile": "new.py"})
        self.assertEqual(write_res["decision"], "deny")
        self.assertIn("/grill-me", write_res["reason"])

    def test_allows_readonly_tools_while_uninterviewed(self):
        (self.cwd / "readme.md").write_text("hello\n", encoding="utf-8")
        self.init_session(
            {"mode": "implement", "objective": "explore first", "allowed_write_scope": ["new.py"]},
            "--require-interview",
        )
        read_res = self.run_pre_tool("view_file", {"AbsolutePath": str(self.cwd / "readme.md")})
        self.assertEqual(read_res["decision"], "allow")

        grep_res = self.run_pre_tool("grep_search", {"SearchPath": str(self.cwd), "Query": "hello"})
        self.assertEqual(grep_res["decision"], "allow")

        list_res = self.run_pre_tool("list_dir", {"DirectoryPath": str(self.cwd)})
        self.assertEqual(list_res["decision"], "allow")

    def test_allows_mutations_when_initialized_with_interviewed(self):
        self.init_session(
            {"mode": "implement", "objective": "ready", "allowed_write_scope": ["new.py"]},
            "--require-interview",
            "--interviewed",
        )
        write_res = self.run_pre_tool("write_to_file", {"TargetFile": "new.py"})
        self.assertEqual(write_res["decision"], "allow")

        exec_res = self.run_pre_tool("run_command", {"CommandLine": "pytest -q"})
        self.assertEqual(exec_res["decision"], "allow")

    def test_allows_delegated_child_session_even_when_interview_required(self):
        # Unit check on helper + end-to-end pre_tool check for child contract with parent_session
        child_contract = {
            "mode": "implement",
            "objective": "delegated slice",
            "parent_session": "parent-abc",
            "require_interview": True,
            "interview_completed": False,
        }
        action = Action(kind="write", tool="write_to_file", paths=["new.py"])
        self.assertFalse(pre_tool.interview_gate_enabled(child_contract, {"conversationId": "child-1"}))
        self.assertIsNone(pre_tool.interview_gate_reason(child_contract, {"conversationId": "child-1"}, action))

    def test_preserves_legacy_contract_behavior_without_interview_fields(self):
        self.init_session(
            {"mode": "implement", "objective": "legacy", "allowed_write_scope": ["new.py"]}
        )
        write_res = self.run_pre_tool("write_to_file", {"TargetFile": "new.py"})
        self.assertEqual(write_res["decision"], "allow")

        exec_res = self.run_pre_tool("run_command", {"CommandLine": "pytest -q"})
        self.assertEqual(exec_res["decision"], "allow")

    def test_env_flag_enforces_gate_for_native_conversations_only(self):
        conv_id = "native-conv-interview-1"
        session = self.init_session(
            {"mode": "implement", "objective": "native env gated", "allowed_write_scope": ["new.py"]},
            conversation_id=conv_id,
        )
        # Denied on native conversation when env flag is set and interview_completed is absent
        denied = self.run_pre_tool(
            "write_to_file",
            {"TargetFile": "new.py"},
            conversation_id=conv_id,
            step_index=1,
            extra_env={"GRAVITAS_REQUIRE_INTERVIEW": "1"},
        )
        self.assertEqual(denied["decision"], "deny")
        self.assertIn("/grill-me", denied["reason"])

        # Allowed once interview_completed is recorded as true
        contract_path = session / "contract.json"
        contract = json.loads(contract_path.read_text(encoding="utf-8"))
        contract["interview_completed"] = True
        contract_path.write_text(json.dumps(contract), encoding="utf-8")

        allowed = self.run_pre_tool(
            "write_to_file",
            {"TargetFile": "new.py"},
            conversation_id=conv_id,
            step_index=2,
            extra_env={"GRAVITAS_REQUIRE_INTERVIEW": "1"},
        )
        self.assertEqual(allowed["decision"], "allow")

    def test_unit_network_action_blocked_when_uninterviewed(self):
        contract = {"require_interview": True, "interview_completed": False}
        net_action = Action(kind="network", tool="run_command", raw_command="curl https://example.com")
        reason = pre_tool.interview_gate_reason(contract, {}, net_action)
        self.assertIsNotNone(reason)
        self.assertIn("/grill-me", reason)


if __name__ == "__main__":
    unittest.main()
