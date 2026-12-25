import importlib.util
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft7Validator, ValidationError


ROOT = Path(__file__).parents[1]
SCRIPTS = Path(
    os.environ.get("GRAVITAS_SCRIPTS_DIR") or ROOT / "plugins" / "gravitas-antigravity" / "scripts"
).expanduser().resolve()
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def run_script(name, payload=None, *args, cwd):
    env = os.environ.copy()
    isolated_home = str(Path(cwd) / ".test-user-home")
    env["HOME"] = isolated_home
    if os.name == "nt":
        env["USERPROFILE"] = isolated_home
    return subprocess.run(
        [sys.executable, str(SCRIPTS / name), *args],
        input=json.dumps(payload) if payload is not None else None,
        text=True,
        capture_output=True,
        cwd=cwd,
        env=env,
        check=False,
    )


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def init(self, contract, task_id="test-task", conversation_id=None):
        args = ["--task-id", task_id, "--contract-json", json.dumps(contract)]
        if conversation_id:
            args.extend(["--conversation-id", conversation_id])
        result = run_script(
            "init_session.py", None, *args, cwd=self.cwd
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.cwd / json.loads(result.stdout)["session_dir"]

    def test_init_creates_recovery_cache_and_coverage(self):
        session = self.init({"mode": "implement", "objective": "x", "acceptance_criteria": ["AC1"]})
        state = json.loads((session / "state.json").read_text())
        self.assertEqual(state["read_files"], [])
        self.assertEqual(json.loads((session / "coverage.json").read_text()), {"AC1": "PENDING"})

    def test_stop_gate_rejects_contract_without_acceptance_criteria(self):
        session = self.init({"mode": "implement", "objective": "x"})
        decision = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "continue")
        self.assertIn("no acceptance criteria", decision["reason"])

    def test_hooks_read_utf8_session_ledgers(self):
        session = self.init({
            "mode": "implement", "objective": "हिंदी", "acceptance_criteria": ["AC1"]
        })
        failure = {"message": "त्रुटि", "fingerprint": "utf8-fixture"}
        (session / "failures.jsonl").write_text(
            json.dumps(failure, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        (session / "evidence.jsonl").write_text(
            json.dumps({"note": "परीक्षण"}, ensure_ascii=False) + "\n", encoding="utf-8"
        )

        def run_cp1252_hook(name, payload):
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "cp1252"
            result = subprocess.run(
                [sys.executable, str(SCRIPTS / name)],
                input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                capture_output=True, cwd=self.cwd, env=env, check=False,
            )
            return result, result.stdout.decode("utf-8"), result.stderr.decode("utf-8")

        pre_tool, pre_stdout, pre_stderr = run_cp1252_hook(
            "pre_tool.py", {"toolCall": {"name": "read_file", "args": {"path": "missing.txt"}}}
        )
        stop, stop_stdout, stop_stderr = run_cp1252_hook(
            "stop_gate.py", {"agent_response": "पूर्ण"}
        )

        self.assertEqual(pre_tool.returncode, 0, pre_stderr)
        self.assertEqual(stop.returncode, 0, stop_stderr)
        self.assertIn("decision", json.loads(pre_stdout))
        self.assertIn("decision", json.loads(stop_stdout))

    def test_hooks_fail_closed_on_preexisting_non_utf8_ledger_bytes(self):
        from evidence_chain import append_evidence

        session = self.init({
            "mode": "implement", "objective": "recover ledger", "acceptance_criteria": ["AC1"]
        })
        append_evidence(session, {"source": "write", "file": "café.py"})
        evidence_path = session / "evidence.jsonl"
        evidence_path.write_bytes(evidence_path.read_bytes().replace(b"caf\xc3\xa9.py", b"caf\xff.py"))
        failure_path = session / "failures.jsonl"
        failure_path.write_text('{"message":"legacy", "fingerprint":"legacy"}\n', encoding="utf-8")

        pre_tool = run_script(
            "pre_tool.py",
            {"toolCall": {"name": "write_to_file", "args": {"TargetFile": "new.py"}}},
            cwd=self.cwd,
        )
        stop = run_script("stop_gate.py", {}, cwd=self.cwd)

        self.assertEqual(pre_tool.returncode, 0, pre_tool.stderr)
        self.assertIn("evidence ledger is invalid", json.loads(pre_tool.stdout)["reason"])
        self.assertNotIn("internal error", pre_tool.stderr.lower())

        failure_path.write_bytes(b'{"message":"old cp1252: \xff", "fingerprint":"legacy"}\n')
        pre_tool = run_script(
            "pre_tool.py",
            {"toolCall": {"name": "write_to_file", "args": {"TargetFile": "new.py"}}},
            cwd=self.cwd,
        )
        self.assertEqual(pre_tool.returncode, 0, pre_tool.stderr)
        self.assertIn("failure ledger contains invalid UTF-8", json.loads(pre_tool.stdout)["reason"])
        self.assertNotIn("internal error", pre_tool.stderr.lower())

        self.assertEqual(stop.returncode, 0, stop.stderr)
        stop_decision = json.loads(stop.stdout)
        self.assertEqual(stop_decision["decision"], "continue")
        self.assertIn("evidence chain invalid", stop_decision["reason"])
        self.assertNotIn("internal error", stop.stderr.lower())

    def test_evidence_hash_handles_surrogateescaped_hook_arguments(self):
        from evidence_chain import canonical_json, sha256

        value = {"content": "legacy byte: \udc8d"}
        expected = hashlib.sha256(
            canonical_json(value).encode("utf-8", errors="surrogatepass")
        ).hexdigest()
        self.assertEqual(sha256(value), expected)

    def test_stop_gate_rejects_missing_contract(self):
        session = self.init({"mode": "implement", "objective": "x", "acceptance_criteria": ["AC1"]})
        (session / "contract.json").unlink()
        decision = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "continue")
        self.assertIn("contract is missing or invalid", decision["reason"])

    def test_stop_gate_rejects_corrupt_contract(self):
        session = self.init({"mode": "implement", "objective": "x", "acceptance_criteria": ["AC1"]})
        (session / "contract.json").write_text("{not-json")
        decision = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "continue")
        self.assertIn("contract is missing or invalid", decision["reason"])
    def test_stop_gate_rejects_missing_evidence_for_criteria(self):
        session = self.init({"mode": "implement", "objective": "x", "acceptance_criteria": ["AC1"]})
        (session / "evidence.jsonl").unlink()
        decision = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "continue")
        self.assertIn("no verification evidence", decision["reason"])

    def test_init_rejects_task_id_path_traversal(self):
        result = run_script(
            "init_session.py", None,
            "--task-id", "../escape", "--contract-json", json.dumps({"mode": "implement", "objective": "x"}),
            cwd=self.cwd,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.cwd.parent / "escape").exists())

    def test_init_rejects_unknown_mode_without_creating_session(self):
        result = run_script(
            "init_session.py", None,
            "--task-id", "invalid-mode",
            "--contract-json", json.dumps({"mode": "yolo-destroy", "objective": "x"}),
            cwd=self.cwd,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown mode", result.stderr)
        self.assertFalse((self.cwd / ".gravitas" / "sessions" / "invalid-mode").exists())

    def test_pre_tool_denies_unknown_mode_contract(self):
        session = self.init({"mode": "implement", "objective": "x"})
        contract_path = session / "contract.json"
        contract = json.loads(contract_path.read_text())
        contract["mode"] = "yolo-destroy"
        contract_path.write_text(json.dumps(contract))
        result = run_script(
            "pre_tool.py",
            {"tool_name": "write_to_file", "tool_input": {"TargetFile": "new.py"}},
            cwd=self.cwd,
        )
        decision = json.loads(result.stdout)
        self.assertEqual(decision["decision"], "deny")
        self.assertIn("Unknown contract mode", decision["reason"])

    def test_plan_only_blocks_shell_mutation(self):
        self.init({"mode": "plan-only", "objective": "x"})
        result = run_script("pre_tool.py", {"toolCall": {"name": "run_command", "args": {"CommandLine": "git commit -m nope"}}}, cwd=self.cwd)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_scope_uses_path_boundaries(self):
        self.init({"mode": "implement", "objective": "x", "allowed_write_scope": ["src/api"]})
        result = run_script("pre_tool.py", {"tool_name": "write_to_file", "tool_input": {"TargetFile": "src/api-evil/x.py"}}, cwd=self.cwd)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_absolute_read_allows_relative_write_and_new_file(self):
        session = self.init({"mode": "implement", "objective": "x"})
        target = self.cwd / "existing.py"
        target.write_text("x = 1\n")
        (session / "evidence.jsonl").write_text(json.dumps({
            "source": "read", "file": str(target),
            "file_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        }) + "\n")
        existing = run_script("pre_tool.py", {"tool_name": "write_to_file", "tool_input": {"TargetFile": "existing.py"}}, cwd=self.cwd)
        new = run_script("pre_tool.py", {"tool_name": "write_to_file", "tool_input": {"TargetFile": "new.py"}}, cwd=self.cwd)
        self.assertEqual(json.loads(existing.stdout)["decision"], "allow")
        self.assertEqual(json.loads(new.stdout)["decision"], "allow")

    def test_destructive_command_requires_confirmation(self):
        self.init({"mode": "implement", "objective": "x"})
        result = run_script("pre_tool.py", {"tool_name": "run_command", "tool_input": {"CommandLine": "rm stale.txt"}}, cwd=self.cwd)
        self.assertEqual(json.loads(result.stdout)["decision"], "force_ask")

    def test_model_supplied_confirmation_cannot_bypass_destructive_prompt(self):
        self.init({"mode": "implement", "objective": "x"})
        payload = {"toolCall": {"name": "run_command", "args": {"CommandLine": "rm stale.txt", "confirmed": True}}}
        result = run_script("pre_tool.py", payload, cwd=self.cwd)
        self.assertEqual(json.loads(result.stdout)["decision"], "force_ask")

    def test_existing_write_without_session_is_denied(self):
        (self.cwd / "existing.py").write_text("VALUE = 1\n")
        payload = {"toolCall": {"name": "write_to_file", "args": {"TargetFile": "existing.py"}}}
        result = run_script("pre_tool.py", payload, cwd=self.cwd)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_official_post_tool_payload_records_read_and_returns_json(self):
        session = self.init({"mode": "implement", "objective": "x"})
        target = self.cwd / "module.py"
        target.write_text("VALUE = 1\n")
        payload = {
            "toolCall": {"name": "view_file", "args": {"AbsolutePath": str(target)}},
            "error": "",
        }
        result = run_script("post_tool.py", payload, cwd=self.cwd)
        self.assertEqual(json.loads(result.stdout), {})
        entries = [json.loads(line) for line in (session / "evidence.jsonl").read_text().splitlines()]
        self.assertEqual(entries[-1]["source"], "read")
        self.assertEqual(entries[-1]["file"], str(target.resolve()))
        schema = json.loads((ROOT / "schemas/evidence.schema.json").read_text())
        Draft7Validator(schema).validate(entries[-1])

    def test_invalid_pre_tool_payload_denies_fail_closed(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "pre_tool.py")],
            input="not-json",
            text=True,
            capture_output=True,
            cwd=self.cwd,
            check=False,
        )
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_structurally_invalid_pre_tool_payload_denies_fail_closed(self):
        result = run_script("pre_tool.py", {"toolCall": {"name": "run_command", "args": "not-an-object"}}, cwd=self.cwd)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_command_evidence_is_schema_complete(self):
        session = self.init({"mode": "implement", "objective": "x"})
        payload = {
            "toolCall": {"name": "run_command", "args": {"CommandLine": "pytest -q"}},
            "tool_output": "1 passed",
            "success": True,
        }
        result = run_script("post_tool.py", payload, cwd=self.cwd)
        self.assertEqual(json.loads(result.stdout), {})
        entries = [json.loads(line) for line in (session / "evidence.jsonl").read_text().splitlines()]
        schema = json.loads((ROOT / "schemas/evidence.schema.json").read_text())
        Draft7Validator(schema).validate(entries[-1])
        with self.assertRaises(ValidationError):
            Draft7Validator(schema).validate({"source": "test_run", "timestamp": "2026-01-01T00:00:00Z"})

    def test_evidence_append_enforces_schema_without_skill_rule_text(self):
        import evidence_chain

        rule = "Validate every evidence entry against schemas/evidence.schema.json before appending it."
        skill = (ROOT / "skills/gravitas/SKILL.md").read_text(encoding="utf-8")
        self.assertEqual(skill.count(rule), 1)
        outcomes = []
        contract = {"mode": "implement", "objective": "schema spot check"}

        for with_rule in (True, False):
            workspace = self.cwd / ("rule-present" if with_rule else "rule-removed")
            skill_copy = workspace / ".agents/skills/gravitas/SKILL.md"
            skill_copy.parent.mkdir(parents=True)
            skill_copy.write_text(
                skill if with_rule else skill.replace(rule, ""), encoding="utf-8"
            )
            session = workspace / ".gravitas/sessions/schema-spotcheck"
            session.mkdir(parents=True)
            (session / "contract.json").write_text(json.dumps(contract), encoding="utf-8")
            home = workspace / "home"
            with patch.object(evidence_chain.Path, "home", return_value=home):
                with self.assertRaisesRegex(ValueError, "schema") as raised:
                    evidence_chain.append_evidence(session, {
                        "source": "read",
                        "file": "src/example.py",
                        "reasoning": "unrecognized free-form field",
                    })
            outcomes.append(str(raised.exception))
            ledger = session / "evidence.jsonl"
            self.assertTrue(ledger.is_file())
            self.assertEqual(ledger.read_text(encoding="utf-8"), "")
            self.assertFalse((home / ".gravitas/anchors").exists())

        self.assertEqual(outcomes[0], outcomes[1])

    def test_validator_runner_records_hash_linked_exit_code_evidence(self):
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "tests", "statement": "tests pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": [sys.executable, "-c", "pass"], "criterion_ids": ["tests"]}],
        })
        result = run_script(
            "validator_runner.py", None, "--session-dir", str(session), "--validator-id", "unit",
            "--criterion-id", "tests", "--", sys.executable, "-c", "pass", cwd=self.cwd,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = json.loads((session / "evidence.jsonl").read_text().splitlines()[-1])
        self.assertEqual(entry["exit_code"], 0)
        self.assertEqual(entry["validator_id"], "unit")
        self.assertEqual(Path(entry["working_directory"]), self.cwd.resolve())
        from evidence_chain import sha256
        self.assertEqual(entry["contract_sha256"], sha256(json.loads((session / "contract.json").read_text())))
        self.assertFalse(entry["contract_changed"])
        self.assertIn("event_hash", entry)
        schema = json.loads((ROOT / "schemas/evidence.schema.json").read_text())
        Draft7Validator(schema).validate(entry)
        without_binding = dict(entry)
        without_binding.pop("contract_sha256")
        with self.assertRaises(ValidationError):
            Draft7Validator(schema).validate(without_binding)
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "allow")

    def test_validator_cannot_pass_when_contract_changes_during_execution(self):
        for action in ("modify", "delete", "corrupt"):
            with self.subTest(action=action):
                relative_contract = f".gravitas/sessions/{action}/contract.json"
                script = (
                    "import json,pathlib; "
                    f"p=pathlib.Path({relative_contract!r}); "
                    + ("data=json.loads(p.read_text()); data['objective']='changed'; "
                       "p.write_text(json.dumps(data))" if action == "modify" else
                       "p.unlink()" if action == "delete" else "p.write_text('{')")
                )
                command = [sys.executable, "-c", script]
                session = self.init({
                    "mode": "implement", "objective": "original",
                    "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
                    "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
                }, task_id=action)
                result = run_script("validator_runner.py", None, "--session-dir", str(session),
                                    "--validator-id", "unit", "--criterion-id", "AC1",
                                    "--", *command, cwd=self.cwd)
                self.assertEqual(result.returncode, 1, result.stderr)
                entry = json.loads((session / "evidence.jsonl").read_text().splitlines()[-1])
                self.assertEqual(entry["exit_code"], 0)
                self.assertEqual(entry["verdict"], "FAIL")
                self.assertTrue(entry["contract_changed"])
                Draft7Validator(json.loads((ROOT / "schemas/evidence.schema.json").read_text())).validate(entry)
                gate = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
                self.assertEqual(gate["decision"], "continue")

    def test_contract_revision_invalidates_old_validator_until_rerun(self):
        command = [sys.executable, "-c", "pass"]
        contract = {
            "mode": "implement", "objective": "original",
            "acceptance_criteria": [{"id": "AC1", "statement": "original", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        }
        session = self.init(contract)
        def run_validator():
            return run_script("validator_runner.py", None, "--session-dir", str(session),
                              "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
                              cwd=self.cwd)
        self.assertEqual(run_validator().returncode, 0)
        contract["acceptance_criteria"][0]["statement"] = "revised requirement"
        (session / "contract.json").write_text(json.dumps(contract))
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "continue")
        self.assertEqual(run_validator().returncode, 0)
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "allow")

    def test_legacy_unbound_validator_requires_rerun(self):
        command = [sys.executable, "-c", "pass"]
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        })
        # This deliberately simulates a pre-schema legacy ledger entry.
        (session / "evidence.jsonl").write_text(json.dumps({
            "source": "validator", "validator_id": "unit", "criterion_ids": ["AC1"],
            "command": command, "verdict": "PASS", "exit_code": 0,
        }) + "\n", encoding="utf-8")
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "continue")
        result = run_script("validator_runner.py", None, "--session-dir", str(session),
                            "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
                            cwd=self.cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "allow")

    def test_clock_rollback_write_stales_validator_until_rerun(self):
        import evidence_chain
        command = [sys.executable, "-c", "pass"]
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        })
        def run_validator():
            return run_script("validator_runner.py", None, "--session-dir", str(session),
                              "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
                              cwd=self.cwd)
        self.assertEqual(run_validator().returncode, 0)
        anchor = self.cwd / ".test-user-home" / ".gravitas" / "anchors" / f"{evidence_chain._session_key(session)}.jsonl"
        with patch.object(evidence_chain, "anchor_path", return_value=anchor):
            evidence_chain.append_evidence(session, {
                "source": "write", "file": "a.py", "timestamp": "2000-01-01T00:00:00Z",
            })
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "continue")
        self.assertEqual(run_validator().returncode, 0)
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "allow")

    def test_write_during_validator_run_invalidates_result(self):
        import evidence_chain
        script = (
            "import pathlib,time; pathlib.Path('ready').write_text('ready'); "
            "deadline=time.monotonic()+10; "
            "exec(\"while not pathlib.Path('release').exists() and time.monotonic() < deadline:\\n time.sleep(0.01)\"); "
            "raise SystemExit(0 if pathlib.Path('release').exists() else 1)"
        )
        command = [sys.executable, "-c", script]
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        })
        def run_validator():
            return run_script("validator_runner.py", None, "--session-dir", str(session),
                              "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
                              cwd=self.cwd)
        anchor = self.cwd / ".test-user-home" / ".gravitas" / "anchors" / f"{evidence_chain._session_key(session)}.jsonl"
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(run_validator)
            try:
                deadline = time.monotonic() + 5
                while not (self.cwd / "ready").exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue((self.cwd / "ready").exists(), "validator did not start")
                with patch.object(evidence_chain, "anchor_path", return_value=anchor):
                    evidence_chain.append_evidence(session, {"source": "write", "file": "a.py"})
            finally:
                (self.cwd / "release").write_text("go")
            self.assertEqual(future.result(timeout=10).returncode, 0)
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "continue")
        self.assertEqual(run_validator().returncode, 0)
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "allow")

    def test_opencode_mutation_generation_catches_concurrent_write_despite_clock_rollback(self):
        from gravitas_evidence import is_fresh, opencode_completion_writes

        session_id = "open-code-session"
        session_key = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        session = self.cwd / ".gravitas" / "sessions" / f"opencode-{session_key}"
        session.mkdir(parents=True)
        command = [sys.executable, "-c",
                   "import pathlib,time; pathlib.Path('validator-ready').write_text('ready'); "
                   "deadline=time.monotonic()+10; "
                   "exec(\"while not pathlib.Path('validator-release').exists() and time.monotonic() < deadline:\\n time.sleep(0.01)\")"]
        contract = {
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        }
        (session / "contract.json").write_text(json.dumps(contract))
        args = ["--session-dir", str(session), "--validator-id", "unit",
                "--criterion-id", "AC1", "--", *command]
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(run_script, "validator_runner.py", None, *args, cwd=self.cwd)
            try:
                deadline = time.monotonic() + 5
                while not (self.cwd / "validator-ready").exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue((self.cwd / "validator-ready").exists(), "validator did not start")
                ledger = self.cwd / ".gravitas" / "opencode-completions.jsonl"
                ledger.write_text(json.dumps({
                    "session_id": session_id, "tool": "edit",
                    "args": {"filePath": "module.py"},
                    "timestamp": "2000-01-01T00:00:00Z",
                }) + "\n")
            finally:
                (self.cwd / "validator-release").write_text("go")
            result = future.result(timeout=10)

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        entry = json.loads((session / "evidence.jsonl").read_text().splitlines()[-1])
        self.assertEqual(entry["verdict"], "PASS")
        self.assertEqual(entry["opencode_session_key"], session_key)
        self.assertEqual(entry["opencode_mutation_generation"], 0)
        writes = opencode_completion_writes(self.cwd / ".gravitas" / "opencode-completions.jsonl", session_id)
        self.assertFalse(is_fresh(entry, [entry, *writes]))

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_validator_cannot_pass_after_changing_already_dirty_git_file(self):
        subprocess.run(["git", "init", "-q"], cwd=self.cwd, check=True)
        (self.cwd / ".gitignore").write_text(".gravitas/\n.test-user-home/\n")
        source = self.cwd / "module.py"
        source.write_text("original\n")
        subprocess.run(["git", "add", ".gitignore", "module.py"], cwd=self.cwd, check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "-qm", "fixture"], cwd=self.cwd, check=True)
        source.write_text("first dirty version\n")
        command = [sys.executable, "-c", "from pathlib import Path; Path('module.py').write_text('second dirty version')"]
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        })
        result = run_script("validator_runner.py", None, "--session-dir", str(session),
                            "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
                            cwd=self.cwd)
        self.assertEqual(result.returncode, 1, result.stderr)
        entry = json.loads((session / "evidence.jsonl").read_text().splitlines()[-1])
        self.assertEqual(entry["exit_code"], 0)
        self.assertEqual(entry["verdict"], "FAIL")
        self.assertTrue(entry["source_snapshot_changed"])
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "continue")
        rerun = run_script("validator_runner.py", None, "--session-dir", str(session),
                           "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
                           cwd=self.cwd)
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "allow")

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_external_git_edit_invalidates_completed_validator_until_rerun(self):
        subprocess.run(["git", "init", "-q"], cwd=self.cwd, check=True)
        (self.cwd / ".gitignore").write_text(".gravitas/\n.test-user-home/\n")
        source = self.cwd / "module.py"
        source.write_text("before\n")
        subprocess.run(["git", "add", ".gitignore", "module.py"], cwd=self.cwd, check=True)
        command = [sys.executable, "-c", "pass"]
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        })
        def run_validator():
            return run_script("validator_runner.py", None, "--session-dir", str(session),
                              "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
                              cwd=self.cwd)
        self.assertEqual(run_validator().returncode, 0)
        source.write_text("external edit\n")
        gate = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(gate["decision"], "continue")
        run_script("post_invocation.py", {}, cwd=self.cwd)
        state = json.loads((session / "state.json").read_text())
        self.assertIn("AC1", state["pending_criteria"])
        self.assertEqual(run_validator().returncode, 0)
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "allow")

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_git_snapshot_tracks_content_index_and_untracked_files(self):
        from validator_runner import git_snapshot
        subprocess.run(["git", "init", "-q"], cwd=self.cwd, check=True)
        (self.cwd / ".gitignore").write_text("ignored.tmp\n")
        source = self.cwd / "tracked.py"
        source.write_text("one")
        subprocess.run(["git", "add", ".gitignore", "tracked.py"], cwd=self.cwd, check=True)
        baseline = git_snapshot(self.cwd)
        self.assertEqual(baseline["git_snapshot_status"], "captured")
        source.write_text("two")
        changed = git_snapshot(self.cwd)
        self.assertNotEqual(baseline["working_tree_sha256"], changed["working_tree_sha256"])
        subprocess.run(["git", "add", "tracked.py"], cwd=self.cwd, check=True)
        staged = git_snapshot(self.cwd)
        self.assertNotEqual(changed["working_tree_sha256"], staged["working_tree_sha256"])
        extra = self.cwd / "extra.py"
        extra.write_text("first")
        first = git_snapshot(self.cwd)
        extra.write_text("other")
        second = git_snapshot(self.cwd)
        self.assertNotEqual(first["working_tree_sha256"], second["working_tree_sha256"])
        (self.cwd / "ignored.tmp").write_text("ignored artifact")
        self.assertEqual(second, git_snapshot(self.cwd))

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_git_snapshot_rejects_symlink_outside_workspace(self):
        from validator_runner import git_snapshot
        subprocess.run(["git", "init", "-q"], cwd=self.cwd, check=True)
        with tempfile.TemporaryDirectory() as outside:
            target = Path(outside) / "outside.txt"
            target.write_text("outside")
            try:
                (self.cwd / "link.txt").symlink_to(target)
            except OSError as error:
                self.skipTest(f"symlinks unavailable: {error}")
            self.assertEqual(git_snapshot(self.cwd)["git_snapshot_status"], "unavailable")
            command = [sys.executable, "-c", "pass"]
            session = self.init({
                "mode": "implement", "objective": "x",
                "validators": [{"id": "unit", "command": command}],
            })
            result = run_script("validator_runner.py", None, "--session-dir", str(session),
                                "--validator-id", "unit", "--", *command, cwd=self.cwd)
            self.assertEqual(result.returncode, 1, result.stderr)
            entry = json.loads((session / "evidence.jsonl").read_text().splitlines()[-1])
            self.assertEqual(entry["verdict"], "FAIL")
            self.assertTrue(entry["source_snapshot_incomplete"])

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_non_git_snapshot_is_not_reported_as_empty_tree(self):
        from validator_runner import git_snapshot
        snapshot = git_snapshot(self.cwd)
        self.assertEqual(snapshot["git_snapshot_status"], "not_git")
        self.assertIsNone(snapshot["working_tree_sha256"])

    def test_shell_mutations_emit_write_records(self):
        session = self.init({"mode": "implement", "objective": "x"})
        for cmd in ("echo hi > a.py", "cat x | tee a.py", "sed -i s/a/b/ a.py"):
            payload = {
                "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
                "success": True,
            }
            res = run_script("post_tool.py", payload, cwd=self.cwd)
            self.assertEqual(json.loads(res.stdout), {})
        for cmd in ("ls", "git status", "echo hi"):
            payload = {
                "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
                "success": True,
            }
            res = run_script("post_tool.py", payload, cwd=self.cwd)
            self.assertEqual(json.loads(res.stdout), {})

        entries = [json.loads(line) for line in (session / "evidence.jsonl").read_text().splitlines()]
        writes = [e for e in entries if e.get("source") == "write"]
        self.assertEqual(len(writes), 3)
        for write in writes:
            self.assertEqual(write["file"], str((self.cwd / "a.py").resolve()))
            self.assertTrue(write["success"])

    def test_read_only_shell_command_preserves_validator_freshness(self):
        command = [sys.executable, "-c", "pass"]
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "tests", "statement": "tests pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["tests"]}],
        })
        result = run_script(
            "validator_runner.py", None, "--session-dir", str(session), "--validator-id", "unit",
            "--criterion-id", "tests", "--", *command, cwd=self.cwd,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

        payload = {
            "toolCall": {"name": "run_command", "args": {"CommandLine": "echo hi"}},
            "success": True,
        }
        run_script("post_tool.py", payload, cwd=self.cwd)

        entries = [json.loads(line) for line in (session / "evidence.jsonl").read_text().splitlines()]
        self.assertFalse(any(entry.get("source") == "write" for entry in entries))
        gate = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(gate["decision"], "allow", gate)

    def test_allowed_mutation_stales_evidence_even_without_post_hook(self):
        command = [sys.executable, "-c", "pass"]
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        })
        result = run_script("validator_runner.py", None, "--session-dir", str(session),
                            "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
                            cwd=self.cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = {"toolCall": {"name": "write_to_file", "args": {"TargetFile": "new.py"}}}
        pre = run_script("pre_tool.py", payload, cwd=self.cwd)
        self.assertEqual(json.loads(pre.stdout)["decision"], "allow", pre.stdout)
        (self.cwd / "new.py").write_text("changed without post hook")
        gate = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(gate["decision"], "continue")
        entries = [json.loads(line) for line in (session / "evidence.jsonl").read_text().splitlines()]
        intent = entries[-1]
        self.assertEqual((intent["source"], intent["mutation_phase"]), ("write", "intent"))
        Draft7Validator(json.loads((ROOT / "schemas/evidence.schema.json").read_text())).validate(intent)
        rerun = run_script("validator_runner.py", None, "--session-dir", str(session),
                           "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
                           cwd=self.cwd)
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "allow")

    def test_mutation_intent_anchor_failure_denies_before_action(self):
        session = self.init({"mode": "implement", "objective": "x"})
        anchors = self.cwd / ".test-user-home" / ".gravitas" / "anchors"
        anchors.parent.mkdir(parents=True, exist_ok=True)
        anchors.write_text("not a directory")
        payload = {"toolCall": {"name": "write_to_file", "args": {"TargetFile": "new.py"}}}
        pre = run_script("pre_tool.py", payload, cwd=self.cwd)
        self.assertEqual(pre.returncode, 0, pre.stderr)
        self.assertEqual(json.loads(pre.stdout)["decision"], "deny")
        entry = json.loads((session / "evidence.jsonl").read_text().splitlines()[-1])
        self.assertEqual(entry["mutation_phase"], "intent")
        self.assertTrue(entry["anchor_pending"])
        self.assertFalse((self.cwd / "new.py").exists())

    def test_native_file_write_must_finish_before_validator_starts(self):
        command = [sys.executable, "-c", "pass"]
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        }, conversation_id="native")
        payload = {"conversationId": "native", "stepIdx": 8,
                   "toolCall": {"name": "write_to_file", "args": {"TargetFile": "new.py", "CodeContent": "private content"}}}
        self.assertEqual(json.loads(run_script("pre_tool.py", payload, cwd=self.cwd).stdout)["decision"], "allow")
        args = ["--session-dir", str(session), "--validator-id", "unit", "--criterion-id", "AC1", "--", *command]
        self.assertEqual(run_script("validator_runner.py", None, *args, cwd=self.cwd).returncode, 0)
        self.assertEqual(json.loads(run_script("stop_gate.py", {"conversationId": "native"}, cwd=self.cwd).stdout)["decision"], "continue")
        self.assertEqual(json.loads(run_script("post_tool.py", payload, cwd=self.cwd).stdout), {})
        self.assertEqual(json.loads(run_script("stop_gate.py", {"conversationId": "native"}, cwd=self.cwd).stdout)["decision"], "continue")
        self.assertEqual(run_script("validator_runner.py", None, *args, cwd=self.cwd).returncode, 0)
        self.assertEqual(json.loads(run_script("stop_gate.py", {"conversationId": "native"}, cwd=self.cwd).stdout)["decision"], "allow")
        entries = [json.loads(line) for line in (session / "evidence.jsonl").read_text().splitlines()]
        events = [e for e in entries if e.get("mutation_kind") == "native_file"]
        self.assertEqual([e["mutation_phase"] for e in events], ["intent", "completion"])
        self.assertEqual(events[0]["mutation_id"], events[1]["mutation_id"])
        self.assertNotIn("private content", (session / "evidence.jsonl").read_text())
        for event in events:
            Draft7Validator(json.loads((ROOT / "schemas/evidence.schema.json").read_text())).validate(event)

    def test_native_file_mutation_requires_valid_step(self):
        session = self.init({"mode": "implement", "objective": "x"}, conversation_id="native")
        for step in (None, True, -1, "1"):
            payload = {"conversationId": "native", "stepIdx": step,
                       "toolCall": {"name": "write_to_file", "args": {"TargetFile": "new.py"}}}
            self.assertEqual(json.loads(run_script("pre_tool.py", payload, cwd=self.cwd).stdout)["decision"], "deny")
        self.assertEqual((session / "evidence.jsonl").read_text(), "")

    def test_async_shell_intent_requires_idle_boundary_before_validation(self):
        command = [sys.executable, "-c", "pass"]
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        }, conversation_id="native")
        writer = [sys.executable, "-c", "from pathlib import Path; import time\nwhile not Path('release').exists(): time.sleep(0.01)\nPath('later.py').write_text('changed')"]
        payload = {"conversationId": "native", "stepIdx": 12,
                   "toolCall": {"name": "run_command", "args": {"CommandLine": shlex.join(writer)}}}
        self.assertEqual(json.loads(run_script("pre_tool.py", payload, cwd=self.cwd).stdout)["decision"], "allow")
        process = subprocess.Popen(writer, cwd=self.cwd)
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        # The host can deliver this before the background writer exits.
        self.assertEqual(json.loads(run_script("post_tool.py", payload, cwd=self.cwd).stdout), {})
        args = ["--session-dir", str(session), "--validator-id", "unit", "--criterion-id", "AC1", "--", *command]
        self.assertEqual(run_script("validator_runner.py", None, *args, cwd=self.cwd).returncode, 0)
        self.assertIsNone(process.poll())
        gate = json.loads(run_script("stop_gate.py", {"conversationId": "native"}, cwd=self.cwd).stdout)
        self.assertEqual(gate["decision"], "continue")
        (self.cwd / "release").write_text("go")
        self.assertEqual(process.wait(timeout=5), 0)
        self.assertEqual((self.cwd / "later.py").read_text(), "changed")
        gate = json.loads(run_script("stop_gate.py", {"conversationId": "native", "fullyIdle": True}, cwd=self.cwd).stdout)
        self.assertEqual(gate["decision"], "continue")
        self.assertIn("reconciled", gate["reason"])
        self.assertEqual(run_script("validator_runner.py", None, *args, cwd=self.cwd).returncode, 0)
        gate = json.loads(run_script("stop_gate.py", {"conversationId": "native", "fullyIdle": True}, cwd=self.cwd).stdout)
        self.assertEqual(gate["decision"], "allow")
        events = [json.loads(line) for line in (session / "evidence.jsonl").read_text().splitlines()]
        recorded = [entry for entry in events if entry.get("mutation_kind") in ("native_shell", "native_host")]
        self.assertEqual([entry["mutation_phase"] for entry in recorded], ["intent", "reconciliation"])
        schema = Draft7Validator(json.loads((ROOT / "schemas/evidence.schema.json").read_text()))
        for entry in recorded:
            schema.validate(entry)

    def test_native_shell_mutation_requires_valid_step(self):
        session = self.init({"mode": "implement", "objective": "x"}, conversation_id="native")
        payload = {"conversationId": "native", "toolCall": {"name": "run_command", "args": {"CommandLine": "echo x > new.py"}}}
        self.assertEqual(json.loads(run_script("pre_tool.py", payload, cwd=self.cwd).stdout)["decision"], "deny")
        self.assertEqual((session / "evidence.jsonl").read_text(), "")

    def test_shell_post_event_alone_cannot_close_mutation(self):
        from gravitas_evidence import native_mutations_settled
        identifier = "a" * 64
        intent = {"source": "write", "mutation_kind": "native_shell", "mutation_phase": "intent", "mutation_id": identifier, "event_hash": "one"}
        done = {**intent, "mutation_phase": "completion", "event_hash": "two"}
        self.assertFalse(native_mutations_settled([intent]))
        self.assertFalse(native_mutations_settled([intent, done]))

    def test_ambiguous_native_file_events_never_prove_freshness(self):
        from gravitas_evidence import is_fresh
        identifier = "a" * 64
        def event(phase, mutation_id=identifier):
            return {"source": "write", "mutation_kind": "native_file", "mutation_phase": phase,
                    "mutation_id": mutation_id, "timestamp": "2026-01-01T00:00:00+00:00"}
        intent, done = event("intent"), event("completion")
        for prefix in ([intent], [intent, event("completion", "b" * 64)],
                       [intent, intent, done], [intent, done, done], [done, intent]):
            with self.subTest(prefix=prefix):
                prefix = [{**item, "event_hash": str(index)} for index, item in enumerate(prefix)]
                validation = {"source": "validator", "validation_start_head": prefix[-1]["event_hash"],
                              "timestamp": "2026-01-02T00:00:00+00:00"}
                self.assertFalse(is_fresh(validation, [*prefix, validation]))

    def test_idle_reconciliation_requires_new_validator_and_preserves_later_intents(self):
        from gravitas_evidence import native_file_operations_settled
        command = [sys.executable, "-c", "pass"]
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        }, conversation_id="native")
        payload = {"conversationId": "native", "stepIdx": 8,
                   "toolCall": {"name": "write_to_file", "args": {"TargetFile": "new.py"}}}
        self.assertEqual(json.loads(run_script("pre_tool.py", payload, cwd=self.cwd).stdout)["decision"], "allow")
        args = ["--session-dir", str(session), "--validator-id", "unit", "--criterion-id", "AC1", "--", *command]
        self.assertEqual(run_script("validator_runner.py", None, *args, cwd=self.cwd).returncode, 0)
        gate = json.loads(run_script("stop_gate.py", {"conversationId": "native", "fullyIdle": True}, cwd=self.cwd).stdout)
        self.assertEqual(gate["decision"], "continue")
        self.assertIn("reconciled", gate["reason"])
        events = [json.loads(line) for line in (session / "evidence.jsonl").read_text().splitlines()]
        reconciliation = events[-1]
        Draft7Validator(json.loads((ROOT / "schemas/evidence.schema.json").read_text())).validate(reconciliation)
        self.assertTrue(native_file_operations_settled(events))
        later = {**events[0], "event_hash": "b" * 64}
        self.assertFalse(native_file_operations_settled([events[0], later, reconciliation]))
        self.assertEqual(run_script("validator_runner.py", None, *args, cwd=self.cwd).returncode, 0)
        gate = json.loads(run_script("stop_gate.py", {"conversationId": "native", "fullyIdle": True}, cwd=self.cwd).stdout)
        self.assertEqual(gate["decision"], "allow")

    def test_denied_mutation_does_not_record_intent(self):
        session = self.init({"mode": "plan", "objective": "x"})
        payload = {"toolCall": {"name": "write_to_file", "args": {"TargetFile": "new.py"}}}
        pre = run_script("pre_tool.py", payload, cwd=self.cwd)
        self.assertEqual(json.loads(pre.stdout)["decision"], "deny")
        self.assertEqual((session / "evidence.jsonl").read_text(), "")

    def test_approval_gated_mutation_records_intent_without_command(self):
        session = self.init({"mode": "implement", "objective": "x"})
        payload = {"toolCall": {"name": "run_command", "args": {"CommandLine": "rm private.txt"}}}
        pre = run_script("pre_tool.py", payload, cwd=self.cwd)
        self.assertEqual(json.loads(pre.stdout)["decision"], "force_ask")
        entry = json.loads((session / "evidence.jsonl").read_text().splitlines()[-1])
        self.assertEqual(entry["mutation_phase"], "intent")
        self.assertNotIn("command", entry)

    def test_uncorrelated_validator_post_remains_conservatively_stale(self):
        command = [sys.executable, "-c", "pass"]
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        })
        runner_args = ["--session-dir", str(session), "--validator-id", "unit",
                       "--criterion-id", "AC1", "--", *command]
        enclosing = shlex.join([sys.executable, str(SCRIPTS / "validator_runner.py"), *runner_args])
        payload = {"stepIdx": 3, "toolCall": {"name": "run_command", "args": {"CommandLine": enclosing}}}
        self.assertEqual(json.loads(run_script("pre_tool.py", payload, cwd=self.cwd).stdout)["decision"], "allow")
        validator = run_script("validator_runner.py", None, *runner_args, cwd=self.cwd)
        self.assertEqual(validator.returncode, 0, validator.stderr)
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "allow")
        self.assertEqual(json.loads(run_script("post_tool.py", payload, cwd=self.cwd).stdout), {})
        self.assertEqual(json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)["decision"], "continue")

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_native_validator_is_bound_to_synchronous_host_call(self):
        command = [sys.executable, "-c", "pass"]
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        }, conversation_id="native-validator")
        (self.cwd / ".gitignore").write_text(".test-user-home/\n")
        subprocess.run(["git", "init", "-q"], cwd=self.cwd, check=True)
        user_command = shlex.join([
            "gravitas", "validator", "--native", "--session-dir", str(session),
            "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
        ])
        payload = {
            "conversationId": "native-validator", "stepIdx": 21,
            "toolCall": {"name": "run_command", "args": {"CommandLine": user_command}},
        }
        pre = run_script("pre_tool.py", payload, cwd=self.cwd)
        self.assertEqual(pre.returncode, 0, pre.stderr)
        decision = json.loads(pre.stdout)
        self.assertEqual(decision["decision"], "allow", pre.stdout)
        rewritten = decision["overwrite"]
        self.assertEqual(rewritten["WaitMsBeforeAsync"], 310_000)
        self.assertFalse(rewritten["RunPersistent"])

        env = os.environ.copy()
        isolated_home = str(self.cwd / ".test-user-home")
        env["HOME"] = isolated_home
        if os.name == "nt":
            env["USERPROFILE"] = isolated_home
            actual = subprocess.run(["powershell", "-NoProfile", "-Command", rewritten["CommandLine"]],
                                    cwd=self.cwd, env=env, text=True, capture_output=True, check=False)
        else:
            actual = subprocess.run(shlex.split(rewritten["CommandLine"]), cwd=self.cwd,
                                    env=env, text=True, capture_output=True, check=False)
        self.assertEqual(actual.returncode, 0, actual.stderr + actual.stdout)
        post_payload = {
            **payload,
            "toolCall": {"name": "run_command", "args": {
                **payload["toolCall"]["args"], **rewritten,
            }},
            "success": True,
        }
        post = run_script("post_tool.py", post_payload, cwd=self.cwd)
        self.assertEqual(json.loads(post.stdout), {})
        gate = json.loads(run_script("stop_gate.py", {"conversationId": "native-validator"}, cwd=self.cwd).stdout)
        self.assertEqual(gate["decision"], "allow", gate)

        entries = [json.loads(line) for line in (session / "evidence.jsonl").read_text().splitlines()]
        native = [entry for entry in entries if entry.get("mutation_kind") == "native_validator"]
        self.assertEqual([entry["mutation_phase"] for entry in native], ["intent", "completion"])
        validator = next(entry for entry in entries if entry.get("source") == "validator")
        self.assertLess(entries.index(native[0]), entries.index(validator))
        self.assertLess(entries.index(validator), entries.index(native[1]))
        schema = Draft7Validator(json.loads((ROOT / "schemas/evidence.schema.json").read_text()))
        for entry in [*native, validator]:
            schema.validate(entry)

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_native_validator_post_before_owned_run_cannot_satisfy_freshness(self):
        command = [sys.executable, "-c", "pass"]
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        }, conversation_id="native-validator-order")
        (self.cwd / ".gitignore").write_text(".test-user-home/\n")
        subprocess.run(["git", "init", "-q"], cwd=self.cwd, check=True)
        user_command = shlex.join([
            "gravitas", "validator", "--native", "--session-dir", str(session),
            "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
        ])
        payload = {
            "conversationId": "native-validator-order", "stepIdx": 22,
            "toolCall": {"name": "run_command", "args": {"CommandLine": user_command}},
        }
        pre = json.loads(run_script("pre_tool.py", payload, cwd=self.cwd).stdout)
        self.assertEqual(pre["decision"], "allow")
        post_payload = {
            **payload,
            "toolCall": {"name": "run_command", "args": {
                **payload["toolCall"]["args"], **pre["overwrite"],
            }},
            "success": True,
        }
        run_script("post_tool.py", post_payload, cwd=self.cwd)
        env = os.environ.copy()
        isolated_home = str(self.cwd / ".test-user-home")
        env["HOME"] = isolated_home
        if os.name == "nt":
            env["USERPROFILE"] = isolated_home
            actual = subprocess.run(["powershell", "-NoProfile", "-Command", pre["overwrite"]["CommandLine"]],
                                    cwd=self.cwd, env=env, text=True, capture_output=True, check=False)
        else:
            actual = subprocess.run(shlex.split(pre["overwrite"]["CommandLine"]), cwd=self.cwd,
                                    env=env, text=True, capture_output=True, check=False)
        self.assertNotEqual(actual.returncode, 0)
        self.assertIn("must start immediately after", actual.stderr)
        gate = json.loads(run_script("stop_gate.py", {"conversationId": "native-validator-order"}, cwd=self.cwd).stdout)
        self.assertEqual(gate["decision"], "continue")

    def test_native_validator_form_requires_host_hook(self):
        result = subprocess.run([
            sys.executable, str(ROOT / "gravitas_cli.py"), "validator", "--native",
            "--session-dir", str(self.cwd / ".gravitas" / "sessions" / "missing"),
            "--validator-id", "unit", "--", sys.executable, "-c", "pass",
        ], cwd=self.cwd, text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Antigravity PreToolUse hook", result.stderr)

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_sequential_native_validators_preserve_prior_pass(self):
        command = [sys.executable, "-c", "pass"]
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["one", "two"]}],
            "validators": [{"id": name, "command": command, "criterion_ids": ["AC1"]} for name in ("one", "two")],
        }, conversation_id="native-sequential")
        (self.cwd / ".gitignore").write_text(".test-user-home/\n")
        subprocess.run(["git", "init", "-q"], cwd=self.cwd, check=True)
        env = os.environ.copy()
        isolated_home = str(self.cwd / ".test-user-home")
        env["HOME"] = isolated_home
        if os.name == "nt":
            env["USERPROFILE"] = isolated_home
        for step, name in enumerate(("one", "two")):
            user_command = shlex.join(["gravitas", "validator", "--native", "--session-dir", str(session),
                                       "--validator-id", name, "--criterion-id", "AC1", "--", *command])
            payload = {"conversationId": "native-sequential", "stepIdx": step,
                       "toolCall": {"name": "run_command", "args": {"CommandLine": user_command}}}
            pre = json.loads(run_script("pre_tool.py", payload, cwd=self.cwd).stdout)
            self.assertEqual(pre["decision"], "allow", pre)
            if os.name == "nt":
                actual = subprocess.run(["powershell", "-NoProfile", "-Command", pre["overwrite"]["CommandLine"]],
                                        cwd=self.cwd, env=env, text=True, capture_output=True, check=False)
            else:
                actual = subprocess.run(shlex.split(pre["overwrite"]["CommandLine"]), cwd=self.cwd,
                                        env=env, text=True, capture_output=True, check=False)
            self.assertEqual(actual.returncode, 0, actual.stderr + actual.stdout)
            payload["toolCall"]["args"].update(pre["overwrite"])
            self.assertEqual(json.loads(run_script("post_tool.py", payload, cwd=self.cwd).stdout), {})
        gate = json.loads(run_script("stop_gate.py", {"conversationId": "native-sequential"}, cwd=self.cwd).stdout)
        self.assertEqual(gate["decision"], "allow", gate)

    def test_native_validator_windows_powershell_quoting_roundtrip(self):
        import pre_tool
        args = [
            r"C:\Program Files\Python314\python.exe",
            r"C:\Users\test\New folder\validator_runner.py",
            "--",
            "python",
            "-c",
            'print("hello"); a\'b; foo\\',
            "foo bar\\",
            "",
        ]
        if os.name == "nt":
            formatted = pre_tool._format_native_validator_command(args)
            self.assertTrue(formatted.startswith("& "))
            probe = [
                sys.executable,
                "-c",
                "import sys, json; print(json.dumps(sys.argv[1:]))",
                *args[1:],
            ]
            ps_cmd = pre_tool._format_native_validator_command(probe)
            res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd],
                                 text=True, capture_output=True, check=False)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(json.loads(res.stdout.strip()), args[1:])
        else:
            formatted = pre_tool._format_native_validator_command(args)
            self.assertEqual(shlex.split(formatted), args)

    def test_native_validator_request_preserves_windows_backslash_paths(self):
        import pre_tool
        request = pre_tool.native_validator_request(
            r"gravitas validator --native --session-dir C:\repo\.gravitas\sessions\s1 "
            r"--validator-id unit --criterion-id AC1 -- python -m unittest", windows=True)
        self.assertEqual(request["session"], r"C:\repo\.gravitas\sessions\s1")
        self.assertEqual(request["validator"], "unit")
        self.assertEqual(request["criteria"], ["AC1"])
        self.assertEqual(request["command"], ["python", "-m", "unittest"])
        quoted = pre_tool.native_validator_request(
            r'gravitas.exe validator --native --session-dir "C:\My Repo\.gravitas\sessions\s1" '
            r"--validator-id unit -- python -m unittest", windows=True)
        self.assertEqual(quoted["session"], r"C:\My Repo\.gravitas\sessions\s1")
        shim = pre_tool.native_validator_request(
            r"C:\Users\test\AppData\Local\Programs\Python\Scripts\gravitas.cmd validator --native "
            r"--session-dir C:\repo\.gravitas\sessions\s1 --validator-id unit -- python -m unittest",
            windows=True)
        self.assertEqual(shim["session"], r"C:\repo\.gravitas\sessions\s1")
        posix = pre_tool.native_validator_request(
            "gravitas validator --native --session-dir 'my repo/sessions/s1' "
            "--validator-id unit -- python -m unittest", windows=False)
        self.assertEqual(posix["session"], "my repo/sessions/s1")

    def test_shell_mutation_invalidates_prior_validator_pass_end_to_end(self):
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "tests", "statement": "tests pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": [sys.executable, "-c", "pass"], "criterion_ids": ["tests"]}],
        })
        result = run_script(
            "validator_runner.py", None, "--session-dir", str(session), "--validator-id", "unit",
            "--criterion-id", "tests", "--", sys.executable, "-c", "pass", cwd=self.cwd,
        )
        self.assertEqual(result.returncode, 0)
        # PASS before shell mutation -> stop gate allows
        gate_before = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(gate_before["decision"], "allow")

        # Mutate file through shell
        payload = {
            "toolCall": {"name": "run_command", "args": {"CommandLine": "echo hi > a.py"}},
            "success": True,
        }
        run_script("post_tool.py", payload, cwd=self.cwd)

        # Stop gate must now refuse completion because the PASS is stale
        gate_after = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(gate_after["decision"], "continue")
        self.assertIn("acceptance criteria have no verification evidence", gate_after["reason"])

    def test_unknown_shell_write_invalidates_prior_validator_pass(self):
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "tests", "statement": "tests pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": [sys.executable, "-c", "pass"], "criterion_ids": ["tests"]}],
        })
        result = run_script(
            "validator_runner.py", None, "--session-dir", str(session), "--validator-id", "unit",
            "--criterion-id", "tests", "--", sys.executable, "-c", "pass", cwd=self.cwd,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        command = "python -c \"open('a.py', 'w').write('x')\""
        result = run_script(
            "post_tool.py",
            {"toolCall": {"name": "run_command", "args": {"CommandLine": command}},
             "success": True},
            cwd=self.cwd,
        )
        self.assertEqual(json.loads(result.stdout), {})
        entries = [json.loads(line) for line in (session / "evidence.jsonl").read_text().splitlines()]
        unknown_write = next(entry for entry in entries if entry.get("source") == "write")
        self.assertIsNone(unknown_write["file"])
        schema = json.loads((ROOT / "schemas/evidence.schema.json").read_text())
        Draft7Validator(schema).validate(unknown_write)
        gate = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertNotEqual(gate["decision"], "allow")

    def test_stop_gate_rejects_forged_validator_command(self):
        declared_command = [sys.executable, "-c", "pass"]
        contract = {
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "tests", "statement": "tests pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": declared_command, "criterion_ids": ["tests"]}],
        }
        session = self.init(contract)
        forged_command = ["attacker-never-ran"]
        from evidence_chain import append_evidence, sha256
        forged = {
            "source": "validator",
            "validator_id": "unit",
            "criterion_ids": ["tests"],
            "command": forged_command,
            "command_sha256": sha256(forged_command),
            "contract_sha256": sha256(contract),
            "contract_changed": False,
            "validation_start_head": None,
            "working_directory": str(self.cwd.resolve()),
            "exit_code": 0,
            "verdict": "PASS",
            "evidence": "validator unit exited 0",
            "stdout_sha256": hashlib.sha256(b"").hexdigest(),
            "stderr_sha256": hashlib.sha256(b"").hexdigest(),
            "working_tree_sha256": None,
            "git_snapshot_status": "not_git",
            "source_snapshot_changed": None,
            "source_snapshot_incomplete": False,
            "duration_ms": 0,
            "timed_out": False,
            "leftover_processes": False,
            "timestamp": "2999-01-01T00:00:00+00:00",
        }
        with patch.dict(
            os.environ, {"HOME": str(self.cwd / ".test-user-home"),
                         "USERPROFILE": str(self.cwd / ".test-user-home")}
        ):
            append_evidence(session, forged)

        gate = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(gate["decision"], "continue")
        self.assertIn("unit", gate["reason"])

    def test_chain_verifier_detects_tampering(self):
        session = self.init({
            "mode": "implement", "objective": "x",
            "validators": [{"id": "unit", "command": [sys.executable, "-c", "pass"]}],
        })
        result = run_script("validator_runner.py", None, "--session-dir", str(session), "--validator-id", "unit", "--", sys.executable, "-c", "pass", cwd=self.cwd)
        self.assertEqual(result.returncode, 0)
        ledger = session / "evidence.jsonl"
        ledger.write_text(ledger.read_text().replace('"exit_code":0', '"exit_code":1'))
        env = os.environ.copy()
        isolated_home = str(self.cwd / ".test-user-home")
        env["HOME"] = isolated_home
        if os.name == "nt":
            env["USERPROFILE"] = isolated_home
        cli = subprocess.run([sys.executable, str(ROOT / "gravitas_cli.py"), "verify", "--session-dir", str(session)], text=True, capture_output=True, cwd=self.cwd, env=env, check=False)
        self.assertNotEqual(cli.returncode, 0)

    def test_validator_runner_rejects_undeclared_criterion_or_command(self):
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "unit", "statement": "unit passes", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": [sys.executable, "-c", "pass"], "criterion_ids": ["unit"]}],
        })
        wrong_criterion = run_script("validator_runner.py", None, "--session-dir", str(session), "--validator-id", "unit", "--criterion-id", "other", "--", sys.executable, "-c", "pass", cwd=self.cwd)
        wrong_command = run_script("validator_runner.py", None, "--session-dir", str(session), "--validator-id", "unit", "--criterion-id", "unit", "--", sys.executable, "-c", "print('not declared')", cwd=self.cwd)
        self.assertNotEqual(wrong_criterion.returncode, 0)
        self.assertIn("unknown structured criterion", wrong_criterion.stderr)
        self.assertNotEqual(wrong_command.returncode, 0)
        self.assertIn("differs from the contract", wrong_command.stderr)

    def test_official_hook_telemetry_cannot_complete_a_contract(self):
        session = self.init({"mode": "implement", "objective": "x", "acceptance_criteria": ["AC1"]})
        payload = {"toolCall": {"name": "run_command", "args": {"CommandLine": "pytest -q"}}, "error": ""}
        self.assertEqual(run_script("post_tool.py", payload, cwd=self.cwd).returncode, 0)
        decision = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "continue")

    def test_native_conversation_without_contract_fails_closed_for_shell(self):
        payload = {"conversationId": "uninitialized", "toolCall": {"name": "run_command", "args": {"CommandLine": "pytest -q"}}}
        decision = json.loads(run_script("pre_tool.py", payload, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "deny")

    def test_conversation_ids_isolate_read_before_write_state(self):
        first = self.init({"mode": "implement", "objective": "first"}, task_id="first", conversation_id="conversation-a")
        second = self.init({"mode": "implement", "objective": "second"}, task_id="second", conversation_id="conversation-b")
        target = self.cwd / "existing.py"
        target.write_text("VALUE = 1\n")
        (first / "evidence.jsonl").write_text(json.dumps({
            "source": "read", "file": str(target),
            "file_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        }) + "\n")
        first_payload = {"conversationId": "conversation-a", "stepIdx": 1, "toolCall": {"name": "write_to_file", "args": {"TargetFile": "existing.py"}}}
        second_payload = {"conversationId": "conversation-b", "stepIdx": 1, "toolCall": {"name": "write_to_file", "args": {"TargetFile": "existing.py"}}}
        self.assertEqual(json.loads(run_script("pre_tool.py", first_payload, cwd=self.cwd).stdout)["decision"], "allow")
        self.assertEqual(json.loads(run_script("pre_tool.py", second_payload, cwd=self.cwd).stdout)["decision"], "deny")
        self.assertNotEqual(first, second)

    def test_post_tool_redacts_secrets_before_persisting(self):
        session = self.init({"mode": "implement", "objective": "x"}, conversation_id="private-conversation")
        payload = {
            "conversationId": "private-conversation",
            "toolCall": {"name": "run_command", "args": {"CommandLine": "pytest", "API_KEY": "sk_1234567890SECRET"}},
            "tool_output": "Authorization: Bearer top-secret-token\nAPI_KEY=sk_1234567890SECRET",
            "success": False,
        }
        self.assertEqual(run_script("post_tool.py", payload, cwd=self.cwd).returncode, 0)
        persisted = "\n".join(path.read_text() for path in (session / "evidence.jsonl", session / "failures.jsonl"))
        self.assertNotIn("top-secret-token", persisted)
        self.assertNotIn("sk_1234567890SECRET", persisted)
        self.assertIn("[REDACTED]", persisted)

    def test_stop_gate_waits_when_antigravity_is_not_idle(self):
        self.init({"mode": "implement", "objective": "x"})
        decision = json.loads(run_script("stop_gate.py", {"fullyIdle": False}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "continue")

    def test_advisory_session_waits_for_idle_before_completion(self):
        self.init({"mode": "research", "objective": "x", "advisory": True})
        for idle in (False, None, "true"):
            with self.subTest(idle=idle):
                decision = json.loads(run_script("stop_gate.py", {"fullyIdle": idle}, cwd=self.cwd).stdout)
                self.assertEqual(decision["decision"], "continue")
                self.assertIn("background work" if idle is False else "idle status is invalid", decision["reason"])
        # Start a fresh attempt without exhausting the stop circuit breaker.
        (self.cwd / ".gravitas" / "sessions" / "test-task" / "stop_gate.log").unlink()
        decision = json.loads(run_script("stop_gate.py", {"fullyIdle": True}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "allow")
        self.assertFalse(decision.get("unverified", False))

    def test_advisory_session_waits_for_registered_work(self):
        session = self.init({"mode": "research", "objective": "x", "advisory": True})
        state_path = session / "state.json"
        state = json.loads(state_path.read_text())
        state["child_sessions"] = [{"key": "nested-child", "status": "running"}]
        state_path.write_text(json.dumps(state))
        decision = json.loads(run_script("stop_gate.py", {"fullyIdle": True}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "continue")
        self.assertIn("nested-child", decision["reason"])
        state["child_sessions"][0]["status"] = "complete"
        state["background_tasks"] = [{"status": "running"}]
        state_path.write_text(json.dumps(state))
        decision = json.loads(run_script("stop_gate.py", {"fullyIdle": True}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "continue")
        self.assertIn("background task", decision["reason"])
        state["background_tasks"][0]["status"] = "complete"
        state_path.write_text(json.dumps(state))
        decision = json.loads(run_script("stop_gate.py", {"fullyIdle": True}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "allow")

    def test_state_and_stop_gate_require_external_evidence(self):
        session = self.init({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "AC1", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": [sys.executable, "-c", "pass"], "criterion_ids": ["AC1"]}],
        })
        result = run_script("validator_runner.py", None, "--session-dir", str(session), "--validator-id", "unit", "--criterion-id", "AC1", "--", sys.executable, "-c", "pass", cwd=self.cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        with (session / "evidence.jsonl").open("a") as ledger:
            ledger.write(json.dumps({"source": "read", "file": "src/x.py"}) + "\n")
        self.assertEqual(run_script("post_invocation.py", {}, cwd=self.cwd).returncode, 0)
        state = json.loads((session / "state.json").read_text())
        self.assertEqual(state["pending_criteria"], [])
        self.assertEqual(state["read_files"], ["src/x.py"])
        decision = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "allow")

    def test_post_invocation_builds_impact_targets(self):
        session = self.init({"mode": "implement", "objective": "x"})
        (self.cwd / "module.py").write_text("VALUE = 1\n")
        (self.cwd / "consumer.py").write_text("from module import VALUE\n")
        (self.cwd / "test_module.py").write_text("from module import VALUE\n")
        (session / "evidence.jsonl").write_text(json.dumps({"source": "write", "file": "module.py"}) + "\n")
        self.assertEqual(run_script("post_invocation.py", {}, cwd=self.cwd).returncode, 0)
        state = json.loads((session / "state.json").read_text())
        self.assertEqual(state["impact_graph"]["module.py"]["callers"], ["consumer.py", "test_module.py"])
        self.assertEqual(state["verification_targets"], ["test_module.py"])

    def test_post_invocation_clears_stale_failures_for_empty_or_malformed_log(self):
        session = self.init({"mode": "implement", "objective": "x"})
        for contents in ("", "not-json\n", "null\n"):
            with self.subTest(contents=contents):
                state = json.loads((session / "state.json").read_text())
                state["known_failures"] = [{"fingerprint": "old"}]
                (session / "state.json").write_text(json.dumps(state))
                (session / "failures.jsonl").write_text(contents)
                result = run_script("post_invocation.py", {}, cwd=self.cwd)
                self.assertEqual(result.returncode, 0, result.stderr)
                updated = json.loads((session / "state.json").read_text())
                self.assertEqual(updated["known_failures"], [])

    def test_post_invocation_clears_stale_failures_for_empty_or_malformed_log(self):
        session = self.init({"mode": "implement", "objective": "x"})
        for contents in ("", "not-json\n", "null\n"):
            with self.subTest(contents=contents):
                state = json.loads((session / "state.json").read_text())
                state["known_failures"] = [{"fingerprint": "old"}]
                (session / "state.json").write_text(json.dumps(state))
                (session / "failures.jsonl").write_text(contents)
                result = run_script("post_invocation.py", {}, cwd=self.cwd)
                self.assertEqual(result.returncode, 0, result.stderr)
                updated = json.loads((session / "state.json").read_text())
                self.assertEqual(updated["known_failures"], [])

    def test_resume_session_emits_compact_state(self):
        session = self.init({"mode": "implement", "objective": "resume", "acceptance_criteria": ["AC1"]})
        state = json.loads((session / "state.json").read_text())
        state.update({"phase": "verify", "read_files": ["src/x.py"], "next_action": "run tests"})
        (session / "state.json").write_text(json.dumps(state))
        result = run_script("resume_session.py", None, "--session-dir", str(session), cwd=self.cwd)
        context = json.loads(result.stdout)
        self.assertEqual(context["phase"], "verify")
        self.assertEqual(context["next_action"], "run tests")

    def test_failed_required_validator_blocks_stop(self):
        session = self.init({
            "mode": "implement", "objective": "x", "acceptance_criteria": ["AC1"],
            "required_validators": ["pytest"],
        })
        (session / "evidence.jsonl").write_text(
            json.dumps({"criterion": "AC1", "source": "validator", "verdict": "PASS"}) + "\n" +
            json.dumps({"source": "test_run", "command": "pytest", "success": False}) + "\n"
        )
        decision = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "continue")
        self.assertIn("acceptance criteria", decision["reason"])

    def test_stop_gate_terminates_unverified_after_three_cycles(self):
        self.init({"mode": "implement", "objective": "x", "acceptance_criteria": ["AC1"]})
        decisions = [
            json.loads(run_script("stop_gate.py", {"fullyIdle": True}, cwd=self.cwd).stdout)
            for _ in range(4)
        ]
        self.assertEqual([d["decision"] for d in decisions],
                         ["continue", "continue", "continue", "allow"])
        # Safe termination is explicitly unverified, never a false PASS.
        self.assertNotIn("unverified", decisions[3])
        self.assertNotIn("deficit", decisions[3])
        self.assertIn("UNVERIFIED", decisions[3].get("reason", ""))

    def test_prior_completed_attempts_do_not_exhaust_circuit_breaker(self):
        self.init({"mode": "implement", "objective": "x", "acceptance_criteria": ["AC1"]})
        log = self.cwd / ".gravitas" / "sessions" / "test-task" / "stop_gate.log"
        log.write_text("".join(
            json.dumps({"decision": "allow", "reason": "all criteria covered"}) + "\n"
            for _ in range(3)
        ), encoding="utf-8")
        decision = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "continue")
        self.assertNotIn("circuit breaker", decision.get("reason", ""))

    def test_continue_streak_still_trips_breaker_after_prior_allow(self):
        self.init({"mode": "implement", "objective": "x", "acceptance_criteria": ["AC1"]})
        log = self.cwd / ".gravitas" / "sessions" / "test-task" / "stop_gate.log"
        log.write_text(
            json.dumps({"decision": "allow", "reason": "previous attempt complete"}) + "\n"
            + "".join(json.dumps({"decision": "continue", "reason": "missing evidence"}) + "\n"
                      for _ in range(3)),
            encoding="utf-8",
        )
        decision = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "allow")
        self.assertNotIn("unverified", decision)
        self.assertNotIn("deficit", decision)
        self.assertIn("UNVERIFIED", decision.get("reason", ""))
        self.assertIn("circuit breaker", decision.get("reason", ""))


if __name__ == "__main__":
    unittest.main()
