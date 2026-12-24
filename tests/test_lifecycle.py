"""Host lifecycle coverage: session attribution, aliases, malformed payloads.

Pins the expected-vs-observed hook event contract for Antigravity native
hooks: every payload shape either attributes to the right session or fails
closed. No required event is silently dropped or misattributed.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
SCRIPTS = Path(
    os.environ.get("GRAVITAS_SCRIPTS_DIR") or ROOT / "plugins" / "gravitas-antigravity" / "scripts"
).expanduser().resolve()
MALFORMED_FIXTURE = ROOT / "tests" / "fixtures" / "antigravity" / "malformed.json"
UNINITIALIZED_FIXTURE = ROOT / "tests" / "fixtures" / "lifecycle" / "uninitialized-session.json"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from gravitas_action import antigravity_envelope
from session_context import conversation_key, session_dir_for_payload
import test_runtime


def run_script(name, raw_stdin, cwd, *, home_root=None):
    env = os.environ.copy()
    isolated_home = str(Path(home_root or cwd) / ".test-user-home")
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


def init_conversation(cwd, conversation_id, task_id, contract=None):
    env = os.environ.copy()
    env["HOME"] = str(Path(cwd) / ".test-user-home")
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "init_session.py"),
         "--task-id", task_id, "--conversation-id", conversation_id,
         "--contract-json", json.dumps(contract or {"mode": "implement", "objective": "x"})],
        text=True, capture_output=True, cwd=cwd, env=env, check=False,
    )
    assert result.returncode == 0, result.stderr
    return Path(cwd) / json.loads(result.stdout)["session_dir"]


class RootSessionBootstrapTests(unittest.TestCase):
    def test_session_start_bootstraps_workspace_scoped_provisional_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, outside, plugin = root / "workspace", root / "outside", root / "plugin"
            for path in (workspace, outside, plugin):
                path.mkdir()
            payload = {
                "conversationId": "root-bootstrap",
                "workspacePaths": [str(workspace)],
                "lastUserInput": "Fix the lesson renderer and explain the validation.",
            }
            result = run_script("session_start.py", json.dumps(payload), plugin, home_root=workspace)
            output = json.loads(result.stdout)
            conv_key = conversation_key(payload)
            assert conv_key is not None
            session = workspace / ".gravitas" / "sessions" / conv_key
            contract = json.loads((session / "contract.json").read_text(encoding="utf-8"))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(contract["provisional"])
            self.assertTrue(contract["advisory"])
            self.assertEqual(contract["objective"], payload["lastUserInput"])
            self.assertEqual(contract["allowed_write_scope"], [str(workspace.resolve())])
            self.assertEqual(contract["acceptance_criteria"], [])
            self.assertIn("UNVERIFIED", output["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertNotIn("type", output["injectSteps"][0])

            status = {**payload, "toolCall": {"name": "run_command", "args": {"CommandLine": "git status --short"}}}
            allowed_status = json.loads(run_script("pre_tool.py", json.dumps(status), plugin, home_root=workspace).stdout)
            self.assertEqual(allowed_status["decision"], "allow", allowed_status)

            write = {**payload, "stepIdx": 1,
                     "toolCall": {"name": "write_to_file", "args": {"TargetFile": "new.py"}}}
            allowed = json.loads(run_script("pre_tool.py", json.dumps(write), plugin, home_root=workspace).stdout)
            self.assertEqual(allowed["decision"], "allow", allowed)
            completed_write = {**write, "success": True}
            self.assertEqual(json.loads(run_script("post_tool.py", json.dumps(completed_write), plugin, home_root=workspace).stdout), {})
            outside_write = {**payload, "toolCall": {"name": "write_to_file", "args": {"TargetFile": str(outside / "new.py")}}}
            denied = json.loads(run_script("pre_tool.py", json.dumps(outside_write), plugin, home_root=workspace).stdout)
            self.assertEqual(denied["decision"], "deny", denied)

            delegate = {**payload, "toolCall": {"name": "invoke_subagent", "args": {"Subagents": []}}}
            denied_delegate = json.loads(run_script("pre_tool.py", json.dumps(delegate), plugin, home_root=workspace).stdout)
            self.assertEqual(denied_delegate["decision"], "deny", denied_delegate)

            stop = json.loads(run_script("stop_gate.py", json.dumps({**payload, "fullyIdle": True}), plugin, home_root=workspace).stdout)
            self.assertEqual(stop["decision"], "allow", stop)
            self.assertNotIn("unverified", stop)
            self.assertIn("UNVERIFIED", stop.get("reason", ""))

    def test_pre_tool_bootstraps_preexisting_root_session_without_session_start(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, outside, plugin = root / "workspace", root / "outside", root / "plugin"
            for path in (workspace, outside, plugin):
                path.mkdir()
            payload = {
                "conversationId": "preexisting-session",
                "workspacePaths": [str(workspace)],
                "lastUserInput": "Continue working in an already-open session.",
                "stepIdx": 1,
                "toolCall": {"name": "write_to_file", "args": {"TargetFile": "new.py"}},
            }
            allowed = json.loads(run_script("pre_tool.py", json.dumps(payload), plugin, home_root=workspace).stdout)
            self.assertEqual(allowed["decision"], "allow", allowed)

            conv_key = conversation_key(payload)
            assert conv_key is not None
            contract = json.loads((workspace / ".gravitas" / "sessions" / conv_key / "contract.json").read_text(encoding="utf-8"))
            self.assertTrue(contract["provisional"])
            self.assertEqual(contract["allowed_write_scope"], [str(workspace.resolve())])

            outside_write = {**payload, "stepIdx": 2, "toolCall": {"name": "write_to_file", "args": {"TargetFile": str(outside / "new.py")}}}
            denied = json.loads(run_script("pre_tool.py", json.dumps(outside_write), plugin, home_root=workspace).stdout)
            self.assertEqual(denied["decision"], "deny", denied)

            unregistered_child = {
                "conversationId": "preexisting-unregistered-child",
                "workspacePaths": [str(workspace)],
                "lastUserInput": "Resume [GRAVITAS-CHILD:child-revoked]",
                "stepIdx": 1,
                "toolCall": {"name": "write_to_file", "args": {"TargetFile": "new.py"}},
            }
            child_denied = json.loads(run_script("pre_tool.py", json.dumps(unregistered_child), plugin, home_root=workspace).stdout)
            self.assertEqual(child_denied["decision"], "deny", child_denied)
            self.assertIn("no contract", child_denied["reason"])

    def test_post_tool_does_not_create_partial_native_root(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace, plugin = Path(directory) / "workspace", Path(directory) / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            payload = {"conversationId": "post-before-start", "workspacePaths": [str(workspace)],
                       "toolCall": {"name": "view_file", "args": {"AbsolutePath": "x"}}}
            result = run_script("post_tool.py", json.dumps(payload), plugin, home_root=workspace)
            self.assertEqual(json.loads(result.stdout), {})
            conv_key = conversation_key(payload)
            assert conv_key is not None
            self.assertFalse((workspace / ".gravitas" / "sessions" / conv_key).exists())

    def test_provisional_root_stop_reconciles_unsettled_native_op_without_blocking(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, plugin = root / "workspace", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            payload = {
                "conversationId": "provisional-idle-reconcile",
                "workspacePaths": [str(workspace)],
                "lastUserInput": "Inspect the repo.",
            }
            start = run_script("session_start.py", json.dumps(payload), plugin, home_root=workspace)
            self.assertEqual(start.returncode, 0, start.stderr)

            cmd = {**payload, "stepIdx": 1,
                   "toolCall": {"name": "run_command", "args": {"CommandLine": "python -c \"print('hi')\""}}}
            allowed = json.loads(run_script("pre_tool.py", json.dumps(cmd), plugin, home_root=workspace).stdout)
            self.assertEqual(allowed["decision"], "allow", allowed)

            stop = json.loads(run_script("stop_gate.py", json.dumps({**payload, "fullyIdle": True}), plugin, home_root=workspace).stdout)
            self.assertEqual(stop["decision"], "allow", stop)
            self.assertNotIn("unverified", stop)
            self.assertIn("UNVERIFIED", stop.get("reason", ""))

            conv_key = conversation_key(payload)
            assert conv_key is not None
            session = workspace / ".gravitas" / "sessions" / conv_key
            events = [json.loads(line) for line in (session / "evidence.jsonl").read_text(encoding="utf-8").splitlines() if line]
            self.assertTrue(any(e.get("mutation_phase") == "reconciliation" for e in events))

    def test_session_start_archives_stale_anchor_from_prior_lifecycle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, plugin = root / "workspace", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            payload = {
                "conversationId": "reinstalled-window",
                "workspacePaths": [str(workspace)],
                "lastUserInput": "Start a new session in the same window.",
            }
            self.assertEqual(run_script("session_start.py", json.dumps(payload), plugin, home_root=workspace).returncode, 0)
            cmd = {**payload, "stepIdx": 1, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -c \"print('first')\""}}}
            first = json.loads(run_script("pre_tool.py", json.dumps(cmd), plugin, home_root=workspace).stdout)
            self.assertEqual(first["decision"], "allow", first)

            # Simulate uninstall/reset clearing the workspace session directory while the user-local anchor remains.
            conv_key = conversation_key(payload)
            assert conv_key is not None
            shutil.rmtree(workspace / ".gravitas" / "sessions" / conv_key)

            # PreToolUse may bootstrap an old conversation that never had an
            # anchor, but a surviving anchor means this conversation key has a
            # prior lifecycle. Keep that evidence and deny until SessionStart.
            anchors_dir = workspace / ".test-user-home" / ".gravitas" / "anchors"
            anchor_file = next(anchors_dir.glob("*.jsonl"))
            original_anchor = anchor_file.read_bytes()
            stale_write = {
                **payload,
                "stepIdx": 2,
                "toolCall": {"name": "write_to_file", "args": {"TargetFile": "must-not-write.py"}},
            }
            stale_denial = json.loads(run_script("pre_tool.py", json.dumps(stale_write), plugin, home_root=workspace).stdout)
            self.assertEqual(stale_denial["decision"], "deny", stale_denial)
            self.assertEqual(anchor_file.read_bytes(), original_anchor)
            self.assertEqual(list(anchors_dir.glob("*.archived.*")), [])

            self.assertEqual(run_script("session_start.py", json.dumps(payload), plugin, home_root=workspace).returncode, 0)
            cmd2 = {**payload, "stepIdx": 3, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -c \"print('second')\""}}}
            second = json.loads(run_script("pre_tool.py", json.dumps(cmd2), plugin, home_root=workspace).stdout)
            self.assertEqual(second["decision"], "allow", second)

            stop = json.loads(run_script("stop_gate.py", json.dumps({**payload, "fullyIdle": True}), plugin, home_root=workspace).stdout)
            self.assertEqual(stop["decision"], "allow", stop)

            archived = list(anchors_dir.glob("*.archived.*"))
            self.assertEqual(len(archived), 1, list(anchors_dir.iterdir()))
            self.assertEqual(archived[0].read_bytes(), original_anchor)

    def test_mid_session_ledger_reset_fails_closed_even_with_new_state_timestamp(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, plugin = root / "workspace", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            payload = {
                "conversationId": "pre-session-anchor-recovery",
                "workspacePaths": [str(workspace)],
                "lastUserInput": "Recover provisional session after anchor mismatch.",
            }
            self.assertEqual(run_script("session_start.py", json.dumps(payload), plugin, home_root=workspace).returncode, 0)
            cmd = {**payload, "stepIdx": 1, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -c \"print('first')\""}}}
            self.assertEqual(json.loads(run_script("pre_tool.py", json.dumps(cmd), plugin, home_root=workspace).stdout)["decision"], "allow")

            conv_key = conversation_key(payload)
            assert conv_key is not None
            session = workspace / ".gravitas" / "sessions" / conv_key
            anchors_dir = workspace / ".test-user-home" / ".gravitas" / "anchors"
            anchor_file = next(anchors_dir.glob("*.jsonl"))
            original_anchor = anchor_file.read_bytes()
            original_anchor_head = original_anchor.splitlines()[0]

            # Workspace state is editable, so advancing created_at cannot
            # authorize rotating an anchor after the session has started.
            (session / "evidence.jsonl").write_text("", encoding="utf-8")
            state_path = session / "state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state["created_at"] = "2099-01-01T00:00:00+00:00"
            state_path.write_text(json.dumps(state), encoding="utf-8")

            cmd2 = {**payload, "stepIdx": 2, "toolCall": {"name": "write_to_file", "args": {"TargetFile": "must-not-write.py"}}}
            provisional_denial = json.loads(run_script("pre_tool.py", json.dumps(cmd2), plugin, home_root=workspace).stdout)
            self.assertEqual(provisional_denial["decision"], "deny", provisional_denial)
            self.assertEqual(anchor_file.read_bytes().splitlines()[0], original_anchor_head)
            self.assertEqual(list(anchors_dir.glob("*.archived.*")), [])

            stop = json.loads(run_script("stop_gate.py", json.dumps({**payload, "fullyIdle": True}), plugin, home_root=workspace).stdout)
            self.assertEqual(stop["decision"], "continue", stop)
            self.assertEqual(anchor_file.read_bytes().splitlines()[0], original_anchor_head)
            self.assertEqual(list(anchors_dir.glob("*.archived.*")), [])

            contract_path = session / "contract.json"
            contract = json.loads(contract_path.read_text(encoding="utf-8"))
            contract["provisional"] = False
            contract_path.write_text(json.dumps(contract), encoding="utf-8")
            (session / "evidence.jsonl").write_text("", encoding="utf-8")
            cmd3 = {**payload, "stepIdx": 3, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -c \"print('tampered')\""}}}
            tampered = json.loads(run_script("pre_tool.py", json.dumps(cmd3), plugin, home_root=workspace).stdout)
            self.assertEqual(tampered["decision"], "deny", tampered)
            self.assertEqual(anchor_file.read_bytes().splitlines()[0], original_anchor_head)
            self.assertEqual(list(anchors_dir.glob("*.archived.*")), [])

    def test_session_start_bootstraps_without_prompt_and_with_multi_root_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace1, workspace2, plugin = root / "ws1", root / "ws2", root / "plugin"
            for path in (workspace1, workspace2, plugin):
                path.mkdir()
            payload = {
                "conversationId": "multi-root-no-prompt",
                "workspacePaths": [str(workspace1), str(workspace2)],
            }
            result = run_script("session_start.py", json.dumps(payload), plugin, home_root=workspace1)
            self.assertEqual(result.returncode, 0, result.stderr)
            conv_key = conversation_key(payload)
            assert conv_key is not None
            session = workspace1 / ".gravitas" / "sessions" / conv_key
            contract = json.loads((session / "contract.json").read_text(encoding="utf-8"))
            self.assertTrue(contract["provisional"])
            self.assertEqual(contract["objective"], "Workspace session")
            self.assertEqual(contract["allowed_write_scope"], [str(workspace1.resolve()), str(workspace2.resolve())])


class AttributionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.temp.name)
        self.saved_cwd = Path.cwd()
        os.chdir(self.cwd)
        self.dir_a = init_conversation(self.cwd, "conv-A", "task-a")
        self.dir_b = init_conversation(self.cwd, "conv-B", "task-b")

    def tearDown(self):
        os.chdir(self.saved_cwd)
        self.temp.cleanup()

    def test_parallel_conversations_resolve_to_own_dirs(self):
        resolved_a = session_dir_for_payload({"conversationId": "conv-A"})
        resolved_b = session_dir_for_payload({"conversationId": "conv-B"})
        assert resolved_a is not None and resolved_b is not None
        self.assertEqual(resolved_a.resolve(), self.dir_a.resolve())
        self.assertEqual(resolved_b.resolve(), self.dir_b.resolve())
        self.assertNotEqual(resolved_a.resolve(), resolved_b.resolve())

    def test_conversation_id_alias_forms_agree(self):
        self.assertEqual(
            conversation_key({"conversationId": "conv-A"}),
            conversation_key({"conversation_id": "conv-A"}),
        )
        resolved = session_dir_for_payload({"conversation_id": "conv-A"})
        assert resolved is not None
        self.assertEqual(
            resolved.resolve(),
            self.dir_a.resolve(),
        )

    def test_unknown_conversation_never_falls_back(self):
        self.assertIsNone(session_dir_for_payload({"conversationId": "conv-unknown"}))
        self.assertIsNone(session_dir_for_payload({"conversation_id": "conv-unknown"}))

    def test_non_dict_payload_has_no_key(self):
        self.assertIsNone(conversation_key("conv-A"))
        self.assertIsNone(conversation_key(None))
        with tempfile.TemporaryDirectory() as empty:
            saved = Path.cwd()
            os.chdir(empty)
            try:
                self.assertIsNone(session_dir_for_payload("conv-A"))
            finally:
                os.chdir(saved)

    def test_envelope_carries_conversation_through_aliases(self):
        base = {"toolCall": {"name": "view_file", "args": {"AbsolutePath": "a.py"}}}
        for payload in (
            {**base, "conversationId": "conv-A"},
            {**base, "conversation_id": "conv-A"},
        ):
            envelope, action = antigravity_envelope(payload)
            assert envelope is not None and action is not None
            self.assertEqual(envelope.conversation_id, "conv-A")
            self.assertEqual(action.kind, "read")


class AgPathAliasLifecycleTests(unittest.TestCase):
    def test_read_file_path_alias_preserves_read_before_write_tracking(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            target = workspace / "src" / "app.py"
            target.parent.mkdir()
            target.write_text("value = 1\n")
            session = init_conversation(workspace, "agy-paths", "task", {
                "mode": "implement",
                "objective": "Track AGY file paths through the lifecycle",
                "allowed_write_scope": ["src/"],
            })
            base = {"conversationId": "agy-paths", "workspacePaths": [str(workspace)]}
            edit = {**base, "stepIdx": 1,
                    "toolCall": {"name": "edit_file", "args": {"Path": str(target)}}}

            before_read = run_script("pre_tool.py", json.dumps(edit), workspace)
            self.assertEqual(json.loads(before_read.stdout)["decision"], "deny", before_read.stdout)

            read = {**base, "success": True,
                    "toolCall": {"name": "read_file", "args": {"Path": str(target)}}}
            after_read = run_script("post_tool.py", json.dumps(read), workspace)
            self.assertEqual(json.loads(after_read.stdout), {})

            after_read_pre = run_script("pre_tool.py", json.dumps(edit), workspace)
            self.assertEqual(json.loads(after_read_pre.stdout)["decision"], "allow", after_read_pre.stdout)
            after_write = run_script("post_tool.py", json.dumps({**edit, "success": True}), workspace)
            self.assertEqual(json.loads(after_write.stdout), {})

            entries = [json.loads(line) for line in (session / "evidence.jsonl").read_text().splitlines()]
            self.assertTrue(any(entry.get("source") == "read" and entry.get("file") == str(target.resolve())
                                for entry in entries))
            self.assertTrue(any(entry.get("source") == "write" and entry.get("file") == str(target.resolve())
                                for entry in entries))


class PostInvocationContractTests(unittest.TestCase):
    def test_uninitialized_native_conversation_does_not_create_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, plugin = root / "workspace", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            payload = {"conversationId": "uninitialized", "workspacePaths": [str(workspace)]}

            result = run_script("post_invocation.py", json.dumps(payload), plugin, home_root=workspace)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"injectSteps": [], "terminationBehavior": ""})
            key = conversation_key(payload)
            assert key is not None
            self.assertFalse((workspace / ".gravitas" / "sessions" / key).exists())

    def test_corrupt_native_contract_does_not_crash_or_update_state(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            session = init_conversation(workspace, "corrupt-native", "task")
            (session / "contract.json").write_text("{broken", encoding="utf-8")
            state_path = session / "state.json"
            state_path.write_text('{"marker":"preserve"}\n', encoding="utf-8")
            payload = {"conversationId": "corrupt-native", "workspacePaths": [str(workspace)]}

            result = run_script("post_invocation.py", json.dumps(payload), workspace)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"injectSteps": [], "terminationBehavior": ""})
            self.assertEqual(state_path.read_text(encoding="utf-8"), '{"marker":"preserve"}\n')


class MalformedPayloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_pre_tool_garbage_denies(self):
        result = run_script("pre_tool.py", "{not-json", self.cwd)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_pre_tool_missing_tool_call_denies(self):
        result = run_script(
            "pre_tool.py", json.dumps({"conversationId": "conv-A"}), self.cwd)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_stop_gate_garbage_continues_never_allows(self):
        result = run_script("stop_gate.py", "{not-json", self.cwd)
        decision = json.loads(result.stdout)
        self.assertEqual(decision["decision"], "continue")
        self.assertIn("unparseable", decision["reason"])

    def test_post_tool_garbage_answers_empty(self):
        result = run_script("post_tool.py", "{not-json", self.cwd)
        self.assertEqual(json.loads(result.stdout), {})

    def test_malformed_fixture_matrix_fails_closed_at_hook_boundaries(self):
        cases = json.loads(MALFORMED_FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(set(cases), {"non_dict", "toolCall_null", "args_string"})
        for name, payload in cases.items():
            with self.subTest(payload=name):
                raw = json.dumps(payload)
                before = run_script("pre_tool.py", raw, self.cwd)
                self.assertEqual(json.loads(before.stdout)["decision"], "deny")
                after = run_script("post_tool.py", raw, self.cwd)
                self.assertEqual(json.loads(after.stdout), {})

    def test_uninitialized_mutation_is_denied_by_both_host_paths(self):
        fixture = json.loads(UNINITIALIZED_FIXTURE.read_text(encoding="utf-8"))
        native_payload = dict(fixture["antigravity"])
        native = run_script("pre_tool.py", json.dumps(native_payload), self.cwd)
        native_decision = json.loads(native.stdout)
        self.assertEqual(native_decision["decision"], "deny")
        self.assertIn("no contract", native_decision["reason"])

        envelope = dict(fixture["opencode"])
        envelope["workspace_roots"] = [str(self.cwd)]
        command = [sys.executable, str(ROOT / "gravitas_cli.py"), "guard",
                   "--envelope", json.dumps(envelope)]
        missing = subprocess.run(command, text=True, capture_output=True,
                                 cwd=self.cwd, check=False)
        missing_decision = json.loads(missing.stdout)
        self.assertEqual(missing_decision["decision"], "deny")
        self.assertEqual(missing_decision["policy_state"], "unconfigured")

        gravitas = self.cwd / ".gravitas"
        gravitas.mkdir()
        (gravitas / "opencode-contract.json").write_text("{not-json", encoding="utf-8")
        degraded = subprocess.run(command, text=True, capture_output=True,
                                  cwd=self.cwd, check=False)
        degraded_decision = json.loads(degraded.stdout)
        self.assertEqual(degraded_decision["decision"], "deny")
        self.assertEqual(degraded_decision["policy_state"], "degraded")

    def test_guard_contract_invalid_utf8_and_non_ascii_utf8(self):
        fixture = json.loads(UNINITIALIZED_FIXTURE.read_text(encoding="utf-8"))
        envelope = dict(fixture["opencode"])
        envelope["workspace_roots"] = [str(self.cwd)]
        command = [sys.executable, str(ROOT / "gravitas_cli.py"), "guard",
                   "--envelope", json.dumps(envelope)]
        gravitas = self.cwd / ".gravitas"
        gravitas.mkdir(exist_ok=True)
        contract_path = gravitas / "opencode-contract.json"

        contract_path.write_bytes(b"\xff\xfe invalid utf8")
        invalid = subprocess.run(command, capture_output=True,
                                 cwd=self.cwd, check=False)
        self.assertEqual(invalid.returncode, 0, invalid.stderr.decode("utf-8", errors="replace"))
        invalid_decision = json.loads(invalid.stdout.decode("utf-8"))
        self.assertEqual(invalid_decision["decision"], "deny")
        self.assertEqual(invalid_decision["policy_state"], "degraded")

        contract_path.write_text(json.dumps({
            "mode": "answer",
            "objective": "quote \u201d test",
        }, ensure_ascii=False), encoding="utf-8")
        env = {**os.environ, "PYTHONUTF8": "0"}
        non_ascii = subprocess.run(command, capture_output=True,
                                   cwd=self.cwd, env=env, check=False)
        self.assertEqual(non_ascii.returncode, 0, non_ascii.stderr.decode("utf-8", errors="replace"))
        non_ascii_decision = json.loads(non_ascii.stdout.decode("utf-8"))
        self.assertEqual(non_ascii_decision["policy_state"], "active")
        self.assertEqual(non_ascii_decision["decision"], "deny")

    def test_pre_tool_renamed_tool_stays_visible(self):
        envelope, action = antigravity_envelope(
            {"toolCall": {"name": "edit_file", "args": {"TargetFile": "a.py"}}})
        assert envelope is not None and action is not None
        self.assertEqual(envelope.tool, "write_to_file")
        self.assertEqual(action.kind, "write")

    def test_unknown_tool_never_gated(self):
        envelope, action = antigravity_envelope(
            {"toolCall": {"name": "future_tool_xyz", "args": {}}})
        assert action is not None
        self.assertEqual(action.kind, "other")
        self.assertEqual(action.mutation, "none")


    def test_session_start_keeps_unregistered_child_marker_uninitialized(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, plugin = root / "workspace", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            payload = {
                "conversationId": "unregistered-child",
                "workspacePaths": [str(workspace)],
                "lastUserInput": "Resume delegated work [GRAVITAS-CHILD:child-revoked]",
            }

            result = run_script(
                "session_start.py", json.dumps(payload), plugin, home_root=workspace,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            conv_key = conversation_key(payload)
            assert conv_key is not None
            session = workspace / ".gravitas" / "sessions" / conv_key
            self.assertFalse((session / "contract.json").exists())


class PluginWorkingDirectoryTests(unittest.TestCase):
    def test_active_host_work_and_children_precede_stop_circuit_breaker(self):
        cases = ("host", "background", "child")
        for active in cases:
            with self.subTest(active=active), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                workspace, plugin = root / "workspace", root / "plugin"
                workspace.mkdir()
                plugin.mkdir()
                session = init_conversation(workspace, "parent", "task", {
                    "mode": "implement", "objective": "x",
                    "acceptance_criteria": [{"id": "AC1", "statement": "pass"}],
                })
                (session / "stop_gate.log").write_text("".join(
                    json.dumps({"decision": "continue", "reason": "prior verification loop"}) + "\n"
                    for _ in range(3)
                ))
                state_path = session / "state.json"
                state = json.loads(state_path.read_text())
                payload: dict[str, object] = {"conversationId": "parent", "workspacePaths": [str(workspace)]}
                if active == "host":
                    payload["fullyIdle"] = False
                else:
                    payload["fullyIdle"] = True
                    if active == "background":
                        state["background_tasks"] = [{"id": "task-1", "status": "running"}]
                    else:
                        state["child_sessions"] = [{"key": "child-1", "status": "incomplete"}]
                    state_path.write_text(json.dumps(state))
                result = run_script("stop_gate.py", json.dumps(payload), plugin, home_root=workspace)
                decision = json.loads(result.stdout)
                self.assertEqual(decision["decision"], "continue", decision)
                self.assertNotIn("unverified", decision)

    def test_overlapping_parallel_child_is_read_only_at_hook_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, plugin = root / "workspace", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            init_conversation(workspace, "parent", "task", {
                "mode": "implement", "objective": "x", "allowed_write_scope": ["."],
                "acceptance_criteria": [{"id": "AC1", "statement": "pass"}],
                "validators": [{"id": "unit", "command": [sys.executable, "-c", "pass"],
                                "criterion_ids": ["AC1"]}],
                "required_validators": ["unit"],
            })
            base = {"workspacePaths": [str(workspace)]}
            spawn = {**base, "conversationId": "parent", "toolCall": {
                "name": "invoke_subagent", "args": {"Subagents": [
                    {"Role": "coder", "Prompt": "First"}, {"Role": "coder", "Prompt": "Second"}]}}}
            response = run_script("pre_tool.py", json.dumps(spawn), plugin, home_root=workspace)
            decision = json.loads(response.stdout)
            self.assertEqual(decision["decision"], "allow", decision)
            prompts = [item["Prompt"] for item in decision["overwrite"]["Subagents"]]
            for index, expected in enumerate(("allow", "deny")):
                child = {**base, "conversationId": f"child-{index}", "lastUserInput": prompts[index]}
                self.assertEqual(json.loads(run_script("session_start.py", json.dumps(child), plugin, home_root=workspace).stdout), {})
                write = {**child, "stepIdx": 3, "toolCall": {"name": "write_to_file", "args": {"TargetFile": f"new-{index}.py"}}}
                actual = json.loads(run_script("pre_tool.py", json.dumps(write), plugin, home_root=workspace).stdout)
                self.assertEqual(actual["decision"], expected, actual)

    def test_existing_child_cannot_mutate_after_parent_revokes_authority(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, plugin = root / "workspace", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            parent = init_conversation(workspace, "parent", "task", {
                "mode": "implement", "objective": "x", "allowed_write_scope": ["."],
                "acceptance_criteria": [{"id": "AC1", "statement": "pass"}],
                "validators": [{"id": "unit", "command": [sys.executable, "-c", "pass"],
                                "criterion_ids": ["AC1"]}],
                "required_validators": ["unit"],
            })
            base = {"workspacePaths": [str(workspace)]}
            spawn = {**base, "conversationId": "parent", "toolCall": {
                "name": "invoke_subagent", "args": {"Subagents": [{"Role": "coder", "Prompt": "Implement"}]}}}
            result = run_script("pre_tool.py", json.dumps(spawn), plugin, home_root=workspace)
            prompt = json.loads(result.stdout)["overwrite"]["Subagents"][0]["Prompt"]
            child = {**base, "conversationId": "child", "lastUserInput": prompt}
            run_script("session_start.py", json.dumps(child), plugin, home_root=workspace)
            action = {**child, "stepIdx": 3, "toolCall": {"name": "write_to_file", "args": {"TargetFile": "new.py"}}}
            self.assertEqual(json.loads(run_script("pre_tool.py", json.dumps(action), plugin, home_root=workspace).stdout)["decision"], "allow")
            parent_contract = json.loads((parent / "contract.json").read_text())
            parent_contract["mode"] = "research"
            (parent / "contract.json").write_text(json.dumps(parent_contract))
            decision = json.loads(run_script("pre_tool.py", json.dumps(action), plugin, home_root=workspace).stdout)
            self.assertEqual(decision["decision"], "deny")
            self.assertIn("authority", decision["reason"])
            child_key = conversation_key(child)
            assert child_key is not None
            child_dir = workspace / ".gravitas" / "sessions" / child_key
            child_contract = json.loads((child_dir / "contract.json").read_text())
            child_contract.pop("parent_session")
            (child_dir / "contract.json").write_text(json.dumps(child_contract))
            decision = json.loads(run_script("pre_tool.py", json.dumps(action), plugin, home_root=workspace).stdout)
            self.assertEqual(decision["decision"], "deny")

    def test_plugin_child_spawn_and_claim_use_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, plugin = root / "workspace", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            parent = init_conversation(workspace, "parent", "task", {
                "mode": "implement", "objective": "x", "allowed_write_scope": ["."],
                "acceptance_criteria": [{"id": "AC1", "statement": "pass"}],
            })
            base = {"workspacePaths": [str(workspace)]}
            spawn = {**base, "conversationId": "parent", "toolCall": {
                "name": "invoke_subagent", "args": {"Subagents": [{"Role": "research", "Prompt": "Inspect"}]}}}
            response = run_script("pre_tool.py", json.dumps(spawn), plugin, home_root=workspace)
            decision = json.loads(response.stdout)
            self.assertEqual(decision["decision"], "allow", decision)
            prompt = decision["overwrite"]["Subagents"][0]["Prompt"]
            child = {**base, "conversationId": "child", "lastUserInput": prompt}
            result = run_script("session_start.py", json.dumps(child), plugin, home_root=workspace)
            self.assertEqual(json.loads(result.stdout), {})
            child_key = conversation_key(child)
            assert child_key is not None
            child_dir = workspace / ".gravitas" / "sessions" / child_key
            self.assertTrue((child_dir / "contract.json").is_file())
            self.assertEqual(json.loads((child_dir / "contract.json").read_text())["mode"], "research")
            self.assertTrue(json.loads((parent / "state.json").read_text())["child_sessions"])
            child_contract = json.loads((child_dir / "contract.json").read_text())
            child_contract.pop("parent_session")
            (child_dir / "contract.json").write_text(json.dumps(child_contract))
            stop = run_script("stop_gate.py", json.dumps({**child, "fullyIdle": True}), plugin, home_root=workspace)
            decision = json.loads(stop.stdout)
            self.assertEqual(decision["decision"], "continue")
            self.assertIn("delegation authority", decision["reason"])
            self.assertFalse((plugin / ".gravitas").exists())

    def test_missing_workspace_from_actual_plugin_root_fails_closed(self):
        payload = {"conversationId": "session", "toolCall": {"name": "view_file", "args": {}}}
        plugin_root = SCRIPTS.parent
        pre = run_script("pre_tool.py", json.dumps(payload), plugin_root)
        self.assertEqual(json.loads(pre.stdout)["decision"], "deny")
        stop = run_script("stop_gate.py", json.dumps(payload), plugin_root)
        self.assertEqual(json.loads(stop.stdout)["decision"], "continue")

    def test_multiple_workspaces_use_first_for_session_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second, plugin = root / "first", root / "second", root / "plugin"
            for path in (first, second, plugin):
                path.mkdir()
            session = init_conversation(first, "multi", "task")
            source = first / "a.py"
            source.write_text("content")
            payload = {"conversationId": "multi", "workspacePaths": [str(first), str(second)],
                       "toolCall": {"name": "view_file", "args": {"AbsolutePath": str(source)}}}
            result = run_script("post_tool.py", json.dumps(payload), plugin, home_root=first)
            self.assertEqual(json.loads(result.stdout), {})
            self.assertTrue((session / "evidence.jsonl").read_text())
            self.assertFalse((second / ".gravitas").exists())
            self.assertFalse((plugin / ".gravitas").exists())

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_hooks_use_workspace_when_launched_from_plugin_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, plugin = root / "workspace", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
            (workspace / ".gitignore").write_text(".gravitas/\n.test-user-home/\n")
            source = workspace / "module.py"
            source.write_text("before\n")
            subprocess.run(["git", "add", ".gitignore", "module.py"], cwd=workspace, check=True)
            command = [sys.executable, "-c", "pass"]
            contract = {
                "mode": "implement", "objective": "x", "allowed_write_scope": ["."],
                "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
                "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
            }
            session = init_conversation(workspace, "plugin-cwd", "task", contract)
            base = {"conversationId": "plugin-cwd", "workspacePaths": [str(workspace)]}
            read = {**base, "toolCall": {"name": "view_file", "args": {"AbsolutePath": str(source)}}}
            post = run_script("post_tool.py", json.dumps(read), plugin, home_root=workspace)
            self.assertEqual(json.loads(post.stdout), {})
            edit = {**base, "stepIdx": 1, "toolCall": {"name": "edit_file", "args": {"TargetFile": str(source)}}}
            pre = run_script("pre_tool.py", json.dumps(edit), plugin, home_root=workspace)
            self.assertEqual(json.loads(pre.stdout)["decision"], "allow", pre.stdout)
            post = run_script("post_tool.py", json.dumps(edit), plugin, home_root=workspace)
            self.assertEqual(json.loads(post.stdout), {})
            validator = test_runtime.run_script("validator_runner.py", None, "--session-dir", str(session),
                                                "--validator-id", "unit", "--criterion-id", "AC1",
                                                "--", *command, cwd=workspace)
            self.assertEqual(validator.returncode, 0, validator.stderr)
            stop = run_script("stop_gate.py", json.dumps(base), plugin, home_root=workspace)
            self.assertEqual(json.loads(stop.stdout)["decision"], "allow", stop.stdout)
            source.write_text("external edit\n")
            stop = run_script("stop_gate.py", json.dumps(base), plugin, home_root=workspace)
            self.assertEqual(json.loads(stop.stdout)["decision"], "continue", stop.stdout)
            post_invocation = run_script("post_invocation.py", json.dumps(base), plugin, home_root=workspace)
            self.assertEqual(post_invocation.returncode, 0, post_invocation.stderr)
            state = json.loads((session / "state.json").read_text())
            self.assertIn("AC1", state["pending_criteria"])
            self.assertFalse((plugin / ".gravitas").exists())

    def test_invalid_workspace_metadata_does_not_write_or_allow(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = Path(directory)
            base = {"conversationId": "session", "workspacePaths": ["relative/path"]}
            pre = {**base, "toolCall": {"name": "write_to_file", "args": {"TargetFile": "x"}}}
            self.assertEqual(json.loads(run_script("pre_tool.py", json.dumps(pre), plugin).stdout)["decision"], "deny")
            self.assertEqual(json.loads(run_script("stop_gate.py", json.dumps(base), plugin).stdout)["decision"], "continue")
            for script in ("session_start.py", "post_tool.py", "post_invocation.py"):
                result = run_script(script, json.dumps(base), plugin)
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((plugin / ".gravitas").exists())

    def test_unknown_native_conversation_cannot_stop_as_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, plugin = root / "workspace", root / "plugin"
            workspace.mkdir()
            plugin.mkdir()
            payload = {"conversationId": "unknown", "workspacePaths": [str(workspace)]}
            result = run_script("stop_gate.py", json.dumps(payload), plugin, home_root=workspace)
            self.assertEqual(result.returncode, 0, result.stderr)
            decision = json.loads(result.stdout)
            self.assertEqual(decision["decision"], "allow")
            self.assertNotIn("unverified", decision)
            self.assertIn("UNVERIFIED", decision.get("reason", ""))

    def test_corrupt_session_files_do_not_crash_guard_or_stop(self):
        for malformed in ("{broken", "[]", "null"):
            with self.subTest(malformed=malformed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                workspace, plugin = root / "workspace", root / "plugin"
                workspace.mkdir()
                plugin.mkdir()
                command = [sys.executable, "-c", "pass"]
                contract = {
                    "mode": "implement", "objective": "x",
                    "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
                    "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
                }
                session = init_conversation(workspace, "broken", "task", contract)
                base = {"conversationId": "broken", "workspacePaths": [str(workspace)]}
                (session / "contract.json").write_text(malformed)
                payload = {**base, "toolCall": {"name": "write_to_file", "args": {"TargetFile": "x"}}}
                result = run_script("pre_tool.py", json.dumps(payload), plugin, home_root=workspace)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["decision"], "deny")
                (session / "contract.json").write_text(json.dumps(contract))
                validator = test_runtime.run_script("validator_runner.py", None, "--session-dir", str(session),
                                                    "--validator-id", "unit", "--criterion-id", "AC1",
                                                    "--", *command, cwd=workspace)
                self.assertEqual(validator.returncode, 0, validator.stderr)
                (session / "state.json").write_text(malformed)
                result = run_script("stop_gate.py", json.dumps(base), plugin, home_root=workspace)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["decision"], "continue")


class EventNameTests(unittest.TestCase):
    def test_hook_event_alias_forms_preserved(self):
        payload = {"toolCall": {"name": "view_file", "args": {}},
                   "hookEventName": "PostToolUse"}
        envelope, _ = antigravity_envelope(payload)
        assert envelope is not None
        self.assertEqual(envelope.event, "PostToolUse")
        payload = {"toolCall": {"name": "view_file", "args": {}},
                   "hookEvent": "PreToolUse"}
        envelope, _ = antigravity_envelope(payload)
        assert envelope is not None
        self.assertEqual(envelope.event, "PreToolUse")

    def test_stop_payload_fully_idle_flag(self):
        payload = {"fullyIdle": True, "terminationReason": "NO_TOOL_CALL"}
        self.assertTrue(payload["fullyIdle"])


if __name__ == "__main__":
    unittest.main()
