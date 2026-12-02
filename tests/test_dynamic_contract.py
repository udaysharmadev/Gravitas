"""Tests for dynamic contract auto-bootstrap, post_invocation safety, stop_gate, and agy CLI tools."""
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

from gravitas_action import antigravity_envelope, target_file
from session_context import conversation_key


def run_script(
    name: str,
    payload: dict | None = None,
    *args: str,
    cwd: Path,
    home_root: Path | None = None,
    extra_env: dict | None = None,
):
    env = os.environ.copy()
    isolated_home = str(Path(home_root or cwd) / ".test-user-home")
    env["HOME"] = isolated_home
    if os.name == "nt":
        env["USERPROFILE"] = isolated_home
    env.pop("GRAVITAS_STRICT_UNINITIALIZED", None)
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


class DynamicContractSchemaTests(unittest.TestCase):
    def setUp(self):
        schema = json.loads((ROOT / "schemas" / "contract.json").read_text(encoding="utf-8"))
        self.validator = Draft7Validator(schema)

    def test_auto_bootstrapped_contract_matches_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            payload = {"conversationId": "schema-conv", "workspacePaths": [str(workspace)]}
            res = run_script("session_start.py", payload, cwd=workspace)
            self.assertEqual(res.returncode, 0, res.stderr)
            session_dir = workspace / ".gravitas" / "sessions" / conversation_key(payload)
            contract = json.loads((session_dir / "contract.json").read_text(encoding="utf-8"))
            self.assertTrue(contract["auto_bootstrapped"])
            errors = list(self.validator.iter_errors(contract))
            self.assertEqual(errors, [], f"unexpected schema errors: {errors}")

    def test_schema_rejects_non_boolean_auto_bootstrapped(self):
        contract = {
            "task_id": "t1",
            "mode": "implement",
            "objective": "test",
            "acceptance_criteria": [],
            "risk_level": "low",
            "budget_profile": "balanced",
            "allowed_write_scope": [],
            "validators": [],
            "required_validators": [],
            "auto_bootstrapped": "yes",
        }
        self.assertTrue(list(self.validator.iter_errors(contract)))


class SessionStartAutoBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = self.root / "workspace"
        self.plugin = self.root / "plugin"
        self.workspace.mkdir()
        self.plugin.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def test_session_start_auto_bootstraps_parent_conversation(self):
        payload = {"conversationId": "parent-1", "workspacePaths": [str(self.workspace)]}
        res = run_script("session_start.py", payload, cwd=self.plugin, home_root=self.workspace)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout), {})

        session_dir = self.workspace / ".gravitas" / "sessions" / conversation_key(payload)
        self.assertTrue((session_dir / "contract.json").is_file())
        self.assertTrue((session_dir / "state.json").is_file())
        self.assertTrue((session_dir / "evidence.jsonl").is_file())
        self.assertTrue((session_dir / "failures.jsonl").is_file())
        self.assertTrue((session_dir / "coverage.json").is_file())

        contract = json.loads((session_dir / "contract.json").read_text(encoding="utf-8"))
        self.assertTrue(contract["auto_bootstrapped"])
        self.assertEqual(contract["mode"], "implement")
        self.assertEqual(contract["session_key"], conversation_key(payload))

    def test_session_start_does_not_overwrite_existing_or_corrupt_contract(self):
        payload = {"conversationId": "existing-1", "workspacePaths": [str(self.workspace)]}
        session_dir = self.workspace / ".gravitas" / "sessions" / conversation_key(payload)
        session_dir.mkdir(parents=True)
        explicit = {"mode": "review", "objective": "explicit contract"}
        (session_dir / "contract.json").write_text(json.dumps(explicit), encoding="utf-8")

        run_script("session_start.py", payload, cwd=self.plugin, home_root=self.workspace)
        loaded = json.loads((session_dir / "contract.json").read_text(encoding="utf-8"))
        self.assertEqual(loaded, explicit)

        # Corrupt contract must also never be overwritten.
        (session_dir / "contract.json").write_text("{corrupt", encoding="utf-8")
        run_script("session_start.py", payload, cwd=self.plugin, home_root=self.workspace)
        self.assertEqual((session_dir / "contract.json").read_text(encoding="utf-8"), "{corrupt")

    def test_session_start_child_claim_takes_precedence_over_auto_bootstrap(self):
        init = run_script(
            "init_session.py",
            None,
            "--task-id", "parent-task",
            "--conversation-id", "parent-conv",
            "--contract-json", json.dumps({
                "mode": "implement",
                "objective": "parent",
                "allowed_write_scope": ["."],
                "acceptance_criteria": [{"id": "AC1", "statement": "done"}],
            }),
            cwd=self.workspace,
        )
        self.assertEqual(init.returncode, 0, init.stderr)
        spawn = {
            "conversationId": "parent-conv",
            "workspacePaths": [str(self.workspace)],
            "toolCall": {
                "name": "invoke_subagent",
                "args": {"Subagents": [{"Role": "research", "Prompt": "Inspect repo"}]},
            },
        }
        pre = run_script("pre_tool.py", spawn, cwd=self.plugin, home_root=self.workspace)
        prompt = json.loads(pre.stdout)["overwrite"]["Subagents"][0]["Prompt"]

        child = {
            "conversationId": "child-conv",
            "workspacePaths": [str(self.workspace)],
            "lastUserInput": prompt,
        }
        res = run_script("session_start.py", child, cwd=self.plugin, home_root=self.workspace)
        self.assertEqual(res.returncode, 0, res.stderr)
        child_dir = self.workspace / ".gravitas" / "sessions" / conversation_key(child)
        child_contract = json.loads((child_dir / "contract.json").read_text(encoding="utf-8"))
        self.assertEqual(child_contract["mode"], "research")
        self.assertNotIn("auto_bootstrapped", child_contract)
        self.assertIn("parent_session", child_contract)

    def test_session_start_respects_strict_uninitialized_flag(self):
        payload = {"conversationId": "strict-conv", "workspacePaths": [str(self.workspace)]}
        res = run_script(
            "session_start.py",
            payload,
            cwd=self.plugin,
            home_root=self.workspace,
            extra_env={"GRAVITAS_STRICT_UNINITIALIZED": "1"},
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse((self.workspace / ".gravitas" / "sessions").exists())


class PreToolLazyBootstrapAndInvariantsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_lazy_bootstrap_enforces_read_before_write_destructive_and_duplicate_failure(self):
        existing = self.cwd / "app.py"
        existing.write_text("x = 1\n", encoding="utf-8")
        conv = "lazy-conv"

        # First write to existing file auto-bootstraps contract and denies for read-before-write.
        write_existing = {
            "conversationId": conv,
            "workspacePaths": [str(self.cwd)],
            "toolCall": {"name": "write_to_file", "args": {"TargetFile": str(existing)}},
        }
        res = json.loads(run_script("pre_tool.py", write_existing, cwd=self.cwd).stdout)
        self.assertEqual(res["decision"], "deny")
        self.assertIn("read", res["reason"].lower())

        session_dir = self.cwd / ".gravitas" / "sessions" / conversation_key(write_existing)
        self.assertTrue((session_dir / "contract.json").is_file())
        self.assertTrue(json.loads((session_dir / "contract.json").read_text())["auto_bootstrapped"])

        # Destructive command triggers force_ask even without stepIdx on auto-bootstrapped contract.
        rm_payload = {
            "conversationId": conv,
            "workspacePaths": [str(self.cwd)],
            "toolCall": {"name": "run_command", "args": {"CommandLine": "rm app.py"}},
        }
        rm_res = json.loads(run_script("pre_tool.py", rm_payload, cwd=self.cwd).stdout)
        self.assertEqual(rm_res["decision"], "force_ask")

        # Duplicate failure prevention still blocks retrying an identical failed command.
        fail_cmd = {
            "conversationId": conv,
            "workspacePaths": [str(self.cwd)],
            "toolCall": {"name": "run_command", "args": {"CommandLine": "pytest -q"}},
            "tool_output": "1 failed",
            "success": False,
        }
        self.assertEqual(run_script("post_tool.py", fail_cmd, cwd=self.cwd).returncode, 0)
        retry = json.loads(run_script("pre_tool.py", fail_cmd, cwd=self.cwd).stdout)
        self.assertEqual(retry["decision"], "deny")
        self.assertIn("failed", retry["reason"].lower())

    def test_lazy_bootstrap_on_read_creates_contract_for_subsequent_post_tool(self):
        sample = self.cwd / "notes.txt"
        sample.write_text("hello\n", encoding="utf-8")
        read_payload = {
            "conversationId": "read-first",
            "workspacePaths": [str(self.cwd)],
            "toolCall": {"name": "read_file", "args": {"Path": str(sample)}},
        }
        pre = json.loads(run_script("pre_tool.py", read_payload, cwd=self.cwd).stdout)
        self.assertEqual(pre["decision"], "allow")
        post = run_script("post_tool.py", read_payload, cwd=self.cwd)
        self.assertEqual(post.returncode, 0, post.stderr)
        session_dir = self.cwd / ".gravitas" / "sessions" / conversation_key(read_payload)
        self.assertTrue((session_dir / "contract.json").is_file())
        entries = [json.loads(line) for line in (session_dir / "evidence.jsonl").read_text().splitlines() if line.strip()]
        self.assertTrue(any(e.get("source") == "read" for e in entries))

    def test_corrupt_contract_still_fails_closed_and_is_not_overwritten(self):
        conv = "corrupt-conv"
        session_dir = self.cwd / ".gravitas" / "sessions" / conversation_key({"conversationId": conv})
        session_dir.mkdir(parents=True)
        for bad in ("{not-json", "[]", "null"):
            with self.subTest(bad=bad):
                (session_dir / "contract.json").write_text(bad, encoding="utf-8")
                payload = {
                    "conversationId": conv,
                    "workspacePaths": [str(self.cwd)],
                    "toolCall": {"name": "write_to_file", "args": {"TargetFile": "new.py"}},
                }
                res = json.loads(run_script("pre_tool.py", payload, cwd=self.cwd).stdout)
                self.assertEqual(res["decision"], "deny")
                self.assertEqual((session_dir / "contract.json").read_text(encoding="utf-8"), bad)

    def test_missing_step_idx_allowed_on_minimal_auto_contract_but_denied_on_explicit_contract(self):
        # Auto-bootstrapped contract without stepIdx allows write and appends write intent.
        auto_payload = {
            "conversationId": "auto-no-step",
            "workspacePaths": [str(self.cwd)],
            "toolCall": {"name": "write_to_file", "args": {"TargetFile": "new_auto.py"}},
        }
        auto_res = json.loads(run_script("pre_tool.py", auto_payload, cwd=self.cwd).stdout)
        self.assertEqual(auto_res["decision"], "allow", auto_res)
        auto_dir = self.cwd / ".gravitas" / "sessions" / conversation_key(auto_payload)
        entries = [json.loads(line) for line in (auto_dir / "evidence.jsonl").read_text().splitlines() if line.strip()]
        self.assertTrue(any(e.get("source") == "write" and e.get("mutation_phase") == "intent" for e in entries))

        # Explicit non-auto-bootstrapped contract without stepIdx still fails closed.
        init = run_script(
            "init_session.py",
            None,
            "--task-id", "explicit-task",
            "--conversation-id", "explicit-no-step",
            "--contract-json", json.dumps({"mode": "implement", "objective": "strict step"}),
            cwd=self.cwd,
        )
        self.assertEqual(init.returncode, 0, init.stderr)
        explicit_payload = {
            "conversationId": "explicit-no-step",
            "workspacePaths": [str(self.cwd)],
            "toolCall": {"name": "write_to_file", "args": {"TargetFile": "new_explicit.py"}},
        }
        explicit_res = json.loads(run_script("pre_tool.py", explicit_payload, cwd=self.cwd).stdout)
        self.assertEqual(explicit_res["decision"], "deny")
        self.assertIn("step index", explicit_res["reason"])

    def test_strict_uninitialized_env_preserves_fail_closed_denial(self):
        for tool, args in (
            ("write_to_file", {"TargetFile": "new.py"}),
            ("run_command", {"CommandLine": "echo hi"}),
            ("run_command", {"CommandLine": "curl https://example.com"}),
        ):
            with self.subTest(tool=tool, args=args):
                payload = {
                    "conversationId": "strict-deny",
                    "workspacePaths": [str(self.cwd)],
                    "toolCall": {"name": tool, "args": args},
                }
                res = json.loads(
                    run_script(
                        "pre_tool.py",
                        payload,
                        cwd=self.cwd,
                        extra_env={"GRAVITAS_STRICT_UNINITIALIZED": "1"},
                    ).stdout
                )
                self.assertEqual(res["decision"], "deny")
                self.assertIn("not initialized", res["reason"])
        self.assertFalse((self.cwd / ".gravitas" / "sessions").exists())


class PostInvocationAndStopGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_post_invocation_never_creates_orphan_state_for_uninitialized_native_conv(self):
        payload = {"conversationId": "orphan-check", "workspacePaths": [str(self.cwd)]}
        res = run_script("post_invocation.py", payload, cwd=self.cwd)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout), {"injectSteps": [], "terminationBehavior": ""})
        self.assertFalse((self.cwd / ".gravitas" / "sessions").exists())

        # Even if a bare directory exists without contract.json, post_invocation must not write state.json.
        bare_dir = self.cwd / ".gravitas" / "sessions" / conversation_key(payload)
        bare_dir.mkdir(parents=True)
        res2 = run_script("post_invocation.py", payload, cwd=self.cwd)
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertFalse((bare_dir / "state.json").exists())

        # Consequently, stop_gate allows clean exit instead of looping 3 times.
        stop = json.loads(run_script("stop_gate.py", payload, cwd=self.cwd).stdout)
        self.assertEqual(stop["decision"], "allow")

    def test_stop_gate_allows_auto_bootstrapped_without_criteria_and_enforces_once_criteria_added(self):
        conv = "auto-stop-conv"
        base = {"conversationId": conv, "workspacePaths": [str(self.cwd)]}
        run_script("session_start.py", base, cwd=self.cwd)
        session_dir = self.cwd / ".gravitas" / "sessions" / conversation_key(base)

        # Running a shell command with stepIdx records intent; auto-bootstrapped stop still allows cleanly.
        pre = json.loads(
            run_script(
                "pre_tool.py",
                {**base, "stepIdx": 1, "toolCall": {"name": "run_command", "args": {"CommandLine": "echo ok"}}},
                cwd=self.cwd,
            ).stdout
        )
        self.assertEqual(pre["decision"], "allow")

        # Non-idle still blocks even on auto-bootstrapped session.
        not_idle = json.loads(run_script("stop_gate.py", {**base, "fullyIdle": False}, cwd=self.cwd).stdout)
        self.assertEqual(not_idle["decision"], "continue")

        # Idle allows clean stop.
        allowed = json.loads(run_script("stop_gate.py", {**base, "fullyIdle": True}, cwd=self.cwd).stdout)
        self.assertEqual(allowed["decision"], "allow")
        self.assertFalse(allowed.get("unverified", False))

        # Adding explicit acceptance criteria engages full strict completion gate.
        contract_path = session_dir / "contract.json"
        contract = json.loads(contract_path.read_text(encoding="utf-8"))
        contract["acceptance_criteria"] = [{"id": "AC-001", "statement": "tests pass"}]
        contract_path.write_text(json.dumps(contract), encoding="utf-8")

        gated = json.loads(run_script("stop_gate.py", {**base, "fullyIdle": True}, cwd=self.cwd).stdout)
        self.assertEqual(gated["decision"], "continue")
        self.assertIn("acceptance criteria", gated["reason"])

    def test_stop_gate_detects_tampered_evidence_on_auto_bootstrapped_session(self):
        conv = "auto-tamper"
        base = {"conversationId": conv, "workspacePaths": [str(self.cwd)]}
        run_script("session_start.py", base, cwd=self.cwd)
        session_dir = self.cwd / ".gravitas" / "sessions" / conversation_key(base)
        run_script(
            "pre_tool.py",
            {**base, "stepIdx": 1, "toolCall": {"name": "write_to_file", "args": {"TargetFile": "a.py"}}},
            cwd=self.cwd,
        )
        # Tamper with evidence.jsonl
        ledger = session_dir / "evidence.jsonl"
        ledger.write_text(ledger.read_text(encoding="utf-8").replace("intent", "forged"), encoding="utf-8")
        stop = json.loads(run_script("stop_gate.py", {**base, "fullyIdle": True}, cwd=self.cwd).stdout)
        self.assertEqual(stop["decision"], "continue")
        self.assertIn("evidence chain invalid", stop["reason"])


class AgyCliToolNormalizationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_read_file_and_path_arg_normalization(self):
        env, action = antigravity_envelope(
            {"toolCall": {"name": "read_file", "args": {"Path": "src/main.py"}}}
        )
        self.assertEqual(env.tool, "view_file")
        self.assertEqual(action.kind, "read")
        self.assertEqual(action.paths, ["src/main.py"])
        self.assertEqual(target_file("read_file", {"path": "a.py"}), "a.py")
        self.assertEqual(target_file("edit_file", {"Path": "b.py"}), "b.py")
        self.assertEqual(target_file("write_file", {"path": "c.py"}), "c.py")

    def test_agy_cli_end_to_end_read_before_write_flow(self):
        target = self.cwd / "module.py"
        target.write_text("VALUE = 1\n", encoding="utf-8")
        conv = "agy-cli-flow"
        base = {"conversationId": conv, "workspacePaths": [str(self.cwd)]}

        # 1. Attempting edit_file(Path=...) before reading is denied (auto-bootstraps contract).
        edit_payload = {
            **base,
            "stepIdx": 1,
            "toolCall": {"name": "edit_file", "args": {"Path": str(target)}},
        }
        pre_edit_denied = json.loads(run_script("pre_tool.py", edit_payload, cwd=self.cwd).stdout)
        self.assertEqual(pre_edit_denied["decision"], "deny")
        self.assertIn("read", pre_edit_denied["reason"].lower())

        # 2. read_file(Path=...) allowed and recorded in evidence.jsonl.
        read_payload = {
            **base,
            "stepIdx": 2,
            "toolCall": {"name": "read_file", "args": {"Path": str(target)}},
        }
        pre_read = json.loads(run_script("pre_tool.py", read_payload, cwd=self.cwd).stdout)
        self.assertEqual(pre_read["decision"], "allow")
        post_read = run_script("post_tool.py", read_payload, cwd=self.cwd)
        self.assertEqual(post_read.returncode, 0, post_read.stderr)

        # 3. edit_file(Path=...) now allowed and post_tool records canonical target path.
        edit_payload["stepIdx"] = 3
        pre_edit = json.loads(run_script("pre_tool.py", edit_payload, cwd=self.cwd).stdout)
        self.assertEqual(pre_edit["decision"], "allow", pre_edit)
        post_edit = run_script("post_tool.py", edit_payload, cwd=self.cwd)
        self.assertEqual(post_edit.returncode, 0, post_edit.stderr)

        # 4. write_file(Path=...) on a new file allowed and recorded with canonical path.
        new_file = self.cwd / "brand_new.py"
        write_payload = {
            **base,
            "stepIdx": 4,
            "toolCall": {"name": "write_file", "args": {"Path": str(new_file)}},
        }
        pre_write = json.loads(run_script("pre_tool.py", write_payload, cwd=self.cwd).stdout)
        self.assertEqual(pre_write["decision"], "allow", pre_write)
        post_write = run_script("post_tool.py", write_payload, cwd=self.cwd)
        self.assertEqual(post_write.returncode, 0, post_write.stderr)

        session_dir = self.cwd / ".gravitas" / "sessions" / conversation_key(base)
        entries = [json.loads(line) for line in (session_dir / "evidence.jsonl").read_text().splitlines() if line.strip()]
        write_files = {e.get("file") for e in entries if e.get("source") == "write" and e.get("file")}
        self.assertIn(str(target.resolve()), write_files)
        self.assertIn(str(new_file.resolve()), write_files)

        # 5. Stop gate allows clean completion.
        stop = json.loads(run_script("stop_gate.py", {**base, "fullyIdle": True}, cwd=self.cwd).stdout)
        self.assertEqual(stop["decision"], "allow", stop)


if __name__ == "__main__":
    unittest.main()
