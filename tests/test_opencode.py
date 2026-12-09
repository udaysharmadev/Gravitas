"""OpenCode V1.18.23/V1.18.29 payload fixtures and adapter tests (V2 unsupported)."""
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).parents[1]
ADAPTER = ROOT / "adapters" / "opencode"
OPENCODE_V1_FIXTURE = ROOT / "tests" / "fixtures" / "opencode" / "v1.18.23.json"
OPENCODE_V1_11829_FIXTURE = ROOT / "tests" / "fixtures" / "opencode" / "v1.18.29.json"
OPENCODE_V2_FIXTURE = ROOT / "tests" / "fixtures" / "opencode" / "v2.2.5.json"
INTERLEAVED_READS_FIXTURE = ROOT / "tests" / "fixtures" / "opencode" / "interleaved-reads.jsonl"
MALFORMED_ENVELOPES_FIXTURE = ROOT / "tests" / "fixtures" / "opencode" / "malformed-envelopes.json"
SLOW_GUARD_FIXTURE = ROOT / "tests" / "fixtures" / "opencode" / "slow-guard.py"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "plugins" / "gravitas-antigravity" / "scripts"))
from gravitas_init import init_antigravity, init_opencode
from gravitas_evidence import opencode_completion_writes


def frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), path
    raw = text[4:].partition("\n---\n")[0]
    data = {}
    for line in raw.splitlines():
        match = re.match(r"^([A-Za-z_]+):\s*(.*)$", line)
        if match:
            data[match.group(1)] = match.group(2).strip()
    return data


class InitTests(unittest.TestCase):
    def test_init_opencode_preserves_unparseable_config(self):
        original = '{\n  // my config\n  "model": "x",\n}\n'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "opencode.json").write_text(original, encoding="utf-8")
            result = init_opencode(root, profile="balanced", source_root=ROOT)
            self.assertTrue(result["ok"], result)
            self.assertEqual((root / "opencode.json").read_text(encoding="utf-8"), original)
            self.assertIn(str(root.resolve() / "opencode.json"), result["skipped"])
            self.assertTrue(result["warnings"])

    def test_init_opencode_preserves_non_object_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "opencode.json").write_text("[1, 2]\n", encoding="utf-8")
            init_opencode(root, profile="balanced", source_root=ROOT)
            self.assertEqual((root / "opencode.json").read_text(encoding="utf-8"), "[1, 2]\n")

    def test_init_opencode_jsonc_only_does_not_create_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = '{\n  // my config\n  "model": "x"\n}\n'
            (root / "opencode.jsonc").write_text(original, encoding="utf-8")
            result = init_opencode(root, profile="balanced", source_root=ROOT)
            self.assertTrue(result["ok"], result)
            self.assertFalse((root / "opencode.json").exists())
            self.assertEqual((root / "opencode.jsonc").read_text(encoding="utf-8"), original)
            self.assertIn(str(root.resolve() / "opencode.jsonc"), result["skipped"])
            self.assertTrue(result["warnings"])

    def test_init_opencode_full_scaffold(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = init_opencode(Path(tmp), profile="balanced", source_root=ROOT)
            self.assertTrue(result["ok"], result)
            root = Path(tmp)
            self.assertTrue((root / ".agents" / "skills" / "gravitas" / "SKILL.md").is_file())
            self.assertTrue((root / ".agents" / "skills" / "gravitas-highstakes" / "SKILL.md").is_file())
            for agent in ("investigator", "reviewer", "impact-auditor", "test-adversary"):
                self.assertTrue((root / ".opencode" / "agents" / f"{agent}.md").is_file(), agent)
            self.assertTrue((root / ".opencode" / "plugins" / "gravitas.js").is_file())
            config = json.loads((root / "opencode.json").read_text())
            self.assertIn("permission", config)
            agents_md = (root / "AGENTS.md").read_text()
            self.assertIn("GRAVITAS-OPENCODE-START", agents_md)
            contract = json.loads((root / ".gravitas" / "opencode-contract.json").read_text())
            self.assertEqual(contract["mode"], "implement")

    def test_init_opencode_selects_pinned_v2_entrypoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = init_opencode(root, profile="balanced", source_root=ROOT,
                                   opencode_version="opencode v2.2.5")
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["plugin_api"], "v2")
            installed = root / ".opencode" / "plugins"
            self.assertEqual((installed / "gravitas.js").read_bytes(),
                             (ADAPTER / "plugin" / "gravitas-v2.js").read_bytes())
            self.assertEqual((installed / "gravitas-core.mjs").read_bytes(),
                             (ADAPTER / "plugin" / "gravitas-core.mjs").read_bytes())
            self.assertFalse((installed / "gravitas-v2.js").exists())

    def test_init_opencode_rejects_unpinned_v2_without_mutating_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = init_opencode(root, profile="balanced", source_root=ROOT,
                                   opencode_version="opencode v2.2.4")
            self.assertFalse(result["ok"])
            self.assertIn("unsupported OpenCode version", result["error"])
            self.assertEqual(list(root.iterdir()), [])

    def test_init_is_idempotent_and_non_clobbering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "opencode.json").write_text(json.dumps({"model": "custom", "permission": {"edit": "deny"}}))
            first = init_opencode(root, profile="strict", source_root=ROOT)
            self.assertTrue(first["ok"])
            config = json.loads((root / "opencode.json").read_text())
            self.assertEqual(config["model"], "custom")
            self.assertEqual(config["permission"], {"edit": "deny"})
            second = init_opencode(root, profile="strict", source_root=ROOT)
            self.assertTrue(second["ok"])
            self.assertTrue(second["skipped"], "rerun must report skips, not rewrites")
            agents_md = (root / "AGENTS.md").read_text()
            self.assertEqual(agents_md.count("GRAVITAS-OPENCODE-START"), 1)

    def test_init_antigravity_skills(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = init_antigravity(Path(tmp), source_root=ROOT)
            self.assertTrue(result["ok"])
            self.assertTrue((Path(tmp) / ".agents" / "skills" / "gravitas" / "SKILL.md").is_file())
            self.assertIn("agy plugin install", result["next"])

    def test_init_cli_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "init",
                 "--host", "opencode", "--profile", "fast", "--root", tmp],
                text=True, capture_output=True, cwd=ROOT, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(json.loads(result.stdout)["ok"])


class AgentTemplateTests(unittest.TestCase):
    def test_agent_frontmatter(self):
        for agent in ("investigator", "reviewer", "impact-auditor", "test-adversary"):
            with self.subTest(agent=agent):
                meta = frontmatter(ADAPTER / "agents" / f"{agent}.md")
                self.assertTrue(meta.get("description"), agent)
                self.assertIn(meta.get("mode"), ("subagent", "primary", "all"), agent)
                body = (ADAPTER / "agents" / f"{agent}.md").read_text()
                self.assertIn("permission:", body, agent)
                self.assertIn("edit: deny", body, agent)

    def test_permission_profiles_parse_and_deny_destructive(self):
        for profile in ("fast", "balanced", "strict"):
            with self.subTest(profile=profile):
                config = json.loads((ADAPTER / "permissions" / f"{profile}.json").read_text())
                bash = config["permission"].get("bash", {})
                self.assertIsInstance(bash, dict, profile)
                for dangerous in ("rm *", "git push *"):
                    self.assertEqual(bash.get(dangerous), "deny", f"{profile}:{dangerous}")


class GuardTests(unittest.TestCase):
    def guard(self, tool, args, contract, cwd=None, session_id=""):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(cwd) if cwd else Path(tmp)
            contract_path = work / "contract.json"
            contract_path.write_text(json.dumps(contract))
            result = subprocess.run(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "guard",
                 "--contract", str(contract_path),
                 "--envelope", json.dumps({"tool": tool, "args": args,
                                            "workspace_roots": [str(work)],
                                            "conversation_id": session_id,
                                            "host": "opencode"})],
                text=True, capture_output=True, cwd=work, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

    def test_read_only_contract_denies_opencode_edit(self):
        verdict = self.guard("edit", {"filePath": "a.py"},
                             {"mode": "plan", "allowed_write_scope": ["."]})
        self.assertEqual(verdict["decision"], "deny")

    def test_implement_allows_in_scope_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.py"
            target.write_text("x = 1\n")
            verdict = self.guard("edit", {"filePath": "a.py"},
                                 {"mode": "implement", "allowed_write_scope": ["."]},
                                 cwd=tmp)
            # read-before-write: existing file never read -> deny is correct
            self.assertEqual(verdict["decision"], "deny")

    def test_recorded_read_satisfies_read_before_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.py"
            target.write_text("x = 1\n")
            reads_dir = Path(tmp) / ".gravitas"
            reads_dir.mkdir()
            (reads_dir / "opencode-reads.jsonl").write_text(
                json.dumps({"session": "", "file": "a.py", "source": "read", "file_sha256": hashlib.sha256(target.read_bytes()).hexdigest()}) + "\n")
            verdict = self.guard("edit", {"filePath": "a.py"},
                                 {"mode": "implement", "allowed_write_scope": ["."]},
                                 cwd=tmp)
            self.assertEqual(verdict["decision"], "allow")

    def test_reads_are_session_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.py"
            target.write_text("x = 1\n")
            reads_dir = Path(tmp) / ".gravitas"
            reads_dir.mkdir()
            (reads_dir / "opencode-reads.jsonl").write_text(
                json.dumps({"session": "other-session", "file": "a.py"}) + "\n"
                + "not-json\n")
            work = Path(tmp)
            contract_path = work / "contract.json"
            contract_path.write_text(json.dumps(
                {"mode": "implement", "allowed_write_scope": ["."]}))
            result = subprocess.run(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "guard",
                 "--contract", str(contract_path),
                 "--envelope", json.dumps({"tool": "edit", "args": {"filePath": "a.py"},
                                            "workspace_roots": [str(work)],
                                            "conversation_id": "my-session",
                                            "host": "opencode"})],
                text=True, capture_output=True, cwd=work, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_interleaved_read_fixture_never_crosses_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name in ("a.py", "b.py", "c.py", "d.py"):
                (work / name).write_text("", encoding="utf-8")
            gravitas = work / ".gravitas"
            gravitas.mkdir()
            (gravitas / "opencode-reads.jsonl").write_text(
                INTERLEAVED_READS_FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")

            for session, own_file, other_file in (
                ("session-a", "a.py", "b.py"),
                ("session-b", "b.py", "a.py"),
            ):
                with self.subTest(session=session):
                    own = self.guard("edit", {"filePath": own_file},
                                     {"mode": "implement", "allowed_write_scope": ["."]},
                                     cwd=work, session_id=session)
                    other = self.guard("edit", {"filePath": other_file},
                                       {"mode": "implement", "allowed_write_scope": ["."]},
                                       cwd=work, session_id=session)
                    self.assertEqual(own["decision"], "allow")
                    self.assertEqual(other["decision"], "deny")

    def test_malformed_guard_envelope_fixture_matrix_denies(self):
        for index, envelope in enumerate(json.loads(
                MALFORMED_ENVELOPES_FIXTURE.read_text(encoding="utf-8"))):
            with self.subTest(index=index):
                result = subprocess.run(
                    [sys.executable, str(ROOT / "gravitas_cli.py"), "guard",
                     "--envelope", json.dumps(envelope)],
                    text=True, capture_output=True, cwd=ROOT, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_opencode_bash_maps_to_shell_policy(self):
        verdict = self.guard("bash", {"command": "rm -rf build/"},
                             {"mode": "implement", "allowed_write_scope": ["."]})
        self.assertEqual(verdict["decision"], "deny")  # force_ask -> deny in shim terms

    def test_task_and_skill_are_visible_only_with_warning(self):
        contract = {"mode": "implement", "allowed_write_scope": ["."]}
        for tool in ("task", "skill"):
            with self.subTest(tool=tool):
                verdict = self.guard(tool, {"description": "delegated work"}, contract)
                self.assertEqual(verdict["decision"], "allow")
                self.assertIn("unknown tool", verdict["warning"])

    def test_garbage_envelope_fails_closed(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "gravitas_cli.py"), "guard",
             "--envelope", "not-json"],
            text=True, capture_output=True, cwd=ROOT, check=False)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_successful_opencode_mutation_stales_only_matching_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gravitas = root / ".gravitas"
            (gravitas / "sessions").mkdir(parents=True)
            (gravitas / "opencode-contract.json").write_text(json.dumps({
                "mode": "implement",
                "allowed_write_scope": ["."],
                "acceptance_criteria": [{"id": "AC1", "statement": "tests pass"}],
            }))
            session_id = "session-a"
            session_dir = gravitas / "sessions" / (
                "opencode-" + hashlib.sha256(session_id.encode("utf-8")).hexdigest()
            )
            session_dir.mkdir()
            old = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
            (session_dir / "evidence.jsonl").write_text(json.dumps({
                "source": "validator", "validator_id": "unit",
                "criterion_ids": ["AC1"], "verdict": "PASS", "exit_code": 0,
                "event_hash": "previous-pass", "timestamp": old,
            }) + "\n")
            completions = [
                {"session_id": "session-a", "tool": "bash",
                 "args": {"command": "echo changed > app.py"}, "success": True,
                 "timestamp": datetime.now(timezone.utc).isoformat()},
                {"session_id": "session-a", "tool": "edit",
                 "args": {"filePath": "ignored.py"}, "success": False,
                 "timestamp": datetime.now(timezone.utc).isoformat()},
                {"session_id": "session-b", "tool": "write",
                 "args": {"filePath": "other.py"}, "success": True,
                 "timestamp": datetime.now(timezone.utc).isoformat()},
            ]
            completion_path = gravitas / "opencode-completions.jsonl"
            completion_path.write_text("".join(
                json.dumps(entry) + "\n" for entry in completions
            ))
            self.assertEqual(len(opencode_completion_writes(completion_path, "session-a")), 2)

            def guard_for(current_session):
                envelope = {
                    "tool": "grep", "args": {"pattern": "value"},
                    "workspace_roots": [str(root)], "host": "opencode",
                    "conversation_id": current_session,
                }
                result = subprocess.run(
                    [sys.executable, str(ROOT / "gravitas_cli.py"), "guard",
                     "--envelope", json.dumps(envelope)],
                    text=True, capture_output=True, cwd=root, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                return json.loads(result.stdout)

            self.assertEqual(guard_for("session-a")["stale_validator_criteria"], ["AC1"])
            self.assertNotIn("stale_validator_criteria", guard_for("session-b"))

    def test_ambiguous_completion_records_invalidate_freshness(self):
        from gravitas_evidence import is_fresh
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "completions.jsonl"
            validator = {"source": "validator", "validation_start_head": None,
                         "timestamp": "2026-01-02T00:00:00Z"}
            for line in ("{broken", "null", json.dumps({"tool": "edit"}),
                         json.dumps({"session_id": "session-a", "tool": "unknown",
                                     "timestamp": "2026-01-03T00:00:00Z"}),
                         json.dumps({"session_id": "", "tool": "edit",
                                     "timestamp": "2026-01-03T00:00:00Z"})):
                with self.subTest(line=line):
                    path.write_text(line + "\n")
                    writes = opencode_completion_writes(path, "session-a")
                    self.assertEqual(len(writes), 1)
                    self.assertFalse(is_fresh(validator, [validator, *writes]))

    def test_empty_session_read_does_not_authorize_named_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.py"
            target.write_text("x = 1\n")
            reads_dir = Path(tmp) / ".gravitas"
            reads_dir.mkdir()
            (reads_dir / "opencode-reads.jsonl").write_text(
                json.dumps({"session": "", "file": "a.py", "source": "read"}) + "\n")
            work = Path(tmp)
            contract_path = work / "contract.json"
            contract_path.write_text(json.dumps(
                {"mode": "implement", "allowed_write_scope": ["."]}))
            result = subprocess.run(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "guard",
                 "--contract", str(contract_path),
                 "--envelope", json.dumps({"tool": "edit", "args": {"filePath": "a.py"},
                                            "workspace_roots": [str(work)],
                                            "conversation_id": "session-a",
                                            "host": "opencode"})],
                text=True, capture_output=True, cwd=work, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_same_session_read_authorizes_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.py"
            target.write_text("x = 1\n")
            reads_dir = Path(tmp) / ".gravitas"
            reads_dir.mkdir()
            (reads_dir / "opencode-reads.jsonl").write_text(
                json.dumps({"session": "session-a", "file": "a.py", "source": "read", "file_sha256": hashlib.sha256(target.read_bytes()).hexdigest()}) + "\n")
            work = Path(tmp)
            contract_path = work / "contract.json"
            contract_path.write_text(json.dumps(
                {"mode": "implement", "allowed_write_scope": ["."]}))
            result = subprocess.run(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "guard",
                 "--contract", str(contract_path),
                 "--envelope", json.dumps({"tool": "edit", "args": {"filePath": "a.py"},
                                            "workspace_roots": [str(work)],
                                            "conversation_id": "session-a",
                                            "host": "opencode"})],
                text=True, capture_output=True, cwd=work, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["decision"], "allow")
            target.write_text("changed externally\n")
            stale = subprocess.run(result.args, text=True, capture_output=True, cwd=work, check=False)
            self.assertEqual(json.loads(stale.stdout)["decision"], "deny")


class ShimMappingTests(unittest.TestCase):
    def run_node(self, script, *, env=None):
        return subprocess.run(["node", "--input-type=module", "-e", script],
                              text=True, capture_output=True, check=False, env=env)

    def install_mock_guard(self, root, *, deny_after=0):
        binary = root / "bin"
        binary.mkdir()
        guard_log = root / "guard.jsonl"
        guard = binary / "gravitas"
        guard.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "path = os.environ['GRAVITAS_GUARD_LOG']\n"
            "with open(path, 'a', encoding='utf-8') as stream: stream.write(sys.argv[3] + '\\n')\n"
            "count = sum(1 for _ in open(path, encoding='utf-8'))\n"
            "deny = int(os.environ.get('GRAVITAS_GUARD_DENY_AFTER', '0'))\n"
            "print(json.dumps({'decision': 'deny' if deny and count >= deny else 'allow', 'reason': 'test deny'}))\n",
            encoding="utf-8",
        )
        guard.chmod(0o755)
        env = dict(os.environ)
        env["PATH"] = str(binary) + os.pathsep + env.get("PATH", "")
        env["GRAVITAS_GUARD_LOG"] = str(guard_log)
        env["GRAVITAS_GUARD_DENY_AFTER"] = str(deny_after)
        return env, guard_log

    def test_mutation_without_session_identity_is_denied_before_guard(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")
        shim = ADAPTER / "plugin" / "gravitas.js"
        script = (
            f"import({json.dumps(shim.as_uri())}).then(async m => {{"
            " const hooks = await m.GravitasPlugin({directory:process.cwd()});"
            " for (const tool of ['bash','edit','write','apply_patch']) {"
            "  try { await hooks['tool.execute.before']({tool,callID:'c'},{args:{command:'echo ok',filePath:'a'}});"
            "    throw new Error('missing denial'); }"
            "  catch (e) { if (!e.message.includes('requires a session id')) throw e; }"
            " }"
            "});"
        )
        result = subprocess.run(["node", "--input-type=module", "-e", script],
                                text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_to_envelope_mapping(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")
        shim = ADAPTER / "plugin" / "gravitas-core.mjs"
        script = (
            f"import('{shim.as_uri()}').then(m => {{"
            "  const dir = '/repo';"
            "  const cases = ["
            "    ['read', {filePath: 'a.py'}],"
            "    ['edit', {filePath: 'a.py'}],"
            "    ['bash', {command: 'rm x'}],"
            "    ['grep', {pattern: 'x'}],"
            "    ['task', {description: 'y'}],"
            "  ];"
            "  console.log(JSON.stringify(cases.map(([t, a]) => m.toEnvelope(t, a, dir, 'session-a'))));"
            "});"
        )
        result = subprocess.run(["node", "--input-type=module", "-e", script],
                                text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        envelopes = json.loads(result.stdout)
        by_tool = {e["tool"]: e for e in envelopes}
        self.assertEqual(by_tool["view_file"]["args"], {"AbsolutePath": "a.py"})
        self.assertEqual(by_tool["write_to_file"]["args"], {"TargetFile": "a.py"})
        self.assertEqual(by_tool["run_command"]["args"], {"CommandLine": "rm x"})
        self.assertEqual(by_tool["grep_search"]["host"], "opencode")
        self.assertEqual(by_tool["task"]["tool"], "task")
        self.assertEqual(envelopes[0]["conversation_id"], "session-a")

    def test_mutation_intent_is_recorded_before_tool_and_after_does_not_add_success(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")
        if os.name == "nt":
            self.skipTest("mock executable PATH fixture is Unix-specific")
        shim = ADAPTER / "plugin" / "gravitas.js"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env, guard_log = self.install_mock_guard(root)
            script = (
                f"import({json.dumps(shim.as_uri())}).then(async m => {{"
                f" const hooks = await m.GravitasPlugin({{directory:{json.dumps(directory)}}});"
                " const input={tool:'bash',sessionID:'session-a',callID:'call-1'};"
                " const args={command:'echo token=secret > a.py'};"
                " await hooks['tool.execute.before'](input,{args});"
                " await hooks['tool.execute.after']({...input,args},{success:true});"
                "});"
            )
            result = subprocess.run(
                ["node", "--input-type=module", "-e", script],
                text=True, capture_output=True, check=False, env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            events = [
                json.loads(line) for line in
                (Path(directory) / ".gravitas" / "opencode-completions.jsonl")
                .read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(len(events), 1)
            self.assertEqual((events[0]["phase"], events[0]["session_id"], events[0]["call_id"]),
                             ("intent", "session-a", "call-1"))
            self.assertIsNone(events[0]["success"])
            self.assertNotIn("secret", events[0]["args"]["command"])
            self.assertEqual(len(guard_log.read_text().splitlines()), 1)

    def test_read_evidence_requires_matching_before_after_and_v1_result_shape(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")
        if os.name == "nt":
            self.skipTest("mock executable PATH fixture is Unix-specific")
        shim = ADAPTER / "plugin" / "gravitas.js"
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "a.py").write_text("read content")
            (Path(directory) / "b.py").write_text("other content")
            env, _ = self.install_mock_guard(Path(directory))
            script = (
                f"import({json.dumps(shim.as_uri())}).then(async m => {{"
                f" const hooks = await m.GravitasPlugin({{directory:{json.dumps(directory)}}});"
                " const before=(sessionID,callID,filePath)=>hooks['tool.execute.before']("
                " {tool:'read',sessionID,callID},{args:{filePath}});"
                " const after=(sessionID,callID,filePath,result={title:'read',output:'content',metadata:{}})=>"
                " hooks['tool.execute.after']({tool:'read',sessionID,callID,args:{filePath}},result);"
                " await before('session-a','good','a.py'); await after('session-a','good','a.py');"
                " await before('session-a','mismatch','a.py'); await after('session-b','mismatch','a.py');"
                " await before('session-a','args-mismatch','a.py'); await after('session-a','args-mismatch','b.py');"
                " await before('session-a','bad-result','a.py'); await after('session-a','bad-result','a.py',{success:true});"
                " await before('session-a','read-error','b.py'); await after('session-a','read-error','b.py',{error:'read failed'});"
                "});"
            )
            result = subprocess.run(
                ["node", "--input-type=module", "-e", script],
                text=True, capture_output=True, check=False, env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            reads_path = Path(directory) / ".gravitas" / "opencode-reads.jsonl"
            rows = [
                json.loads(line) for line in
                reads_path.read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual([(row["session"], row["call_id"], row["file"]) for row in rows],
                             [("session-a", "good", "a.py")])

    def test_slow_guard_timeout_denies_before_hook(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")
        if os.name == "nt":
            self.skipTest("fake executable PATH fixture is Unix-specific")
        shim = ADAPTER / "plugin" / "gravitas.js"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / "bin"
            binary.mkdir()
            started = root / "guard-started"
            guard = binary / "gravitas"
            guard.write_text(
                "#!/bin/sh\nexec " + shlex.quote(sys.executable) + " "
                + shlex.quote(str(SLOW_GUARD_FIXTURE)) + "\n",
                encoding="utf-8",
            )
            guard.chmod(0o755)
            env = dict(os.environ)
            env["PATH"] = str(binary) + os.pathsep + env.get("PATH", "")
            env["GRAVITAS_SLOW_GUARD_STARTED"] = str(started)
            script = (
                f"import({json.dumps(shim.as_uri())}).then(async m => {{"
                f" const hooks = await m.GravitasPlugin({{directory:{json.dumps(directory)}}});"
                " try { await hooks['tool.execute.before']({tool:'read',sessionID:'slow-session',callID:'slow-call',"
                " args:{filePath:'a.py'}},{}); throw new Error('slow guard was not denied'); }"
                " catch (error) { console.log(error.message); }"
                "}).catch(error => { console.error(error.stack); process.exitCode = 1; });"
            )
            result = self.run_node(script, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Gravitas denied read", result.stdout)
            self.assertIn("fail-closed", result.stdout)
            self.assertTrue(started.is_file(), "the timeout fixture must execute")

    def test_versioned_v1_fixture_correlated_reads_are_credited(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")
        if os.name == "nt":
            self.skipTest("mock executable PATH fixture is Unix-specific")
        shim = ADAPTER / "plugin" / "gravitas.js"
        for fixture_path, expected_version in (
            (OPENCODE_V1_FIXTURE, "1.18.23"),
            (OPENCODE_V1_11829_FIXTURE, "1.18.29"),
        ):
            with self.subTest(version=expected_version):
                fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
                self.assertEqual(fixture["version"], expected_version)
                self.assertEqual(fixture["api"], "v1")
                self.assertEqual(fixture["before"]["output"]["args"]["filePath"], "a.py")
                self.assertEqual(fixture["after"]["input"]["args"]["filePath"], "a.py")
                self.assertEqual(set(fixture["after"]["output"]), {"title", "output", "metadata"})
                if expected_version == "1.18.29":
                    self.assertEqual(fixture["provenance"]["kind"], "source-derived-contract")
                    self.assertIn("v1.18.29/packages/plugin/src/index.ts", fixture["provenance"]["source"])
                    self.assertIn("not a live", fixture["provenance"]["note"])
                with tempfile.TemporaryDirectory() as directory:
                    (Path(directory) / "a.py").write_text("read content")
                    env, _ = self.install_mock_guard(Path(directory))
                    script = (
                        f"import({json.dumps(shim.as_uri())}).then(async m => {{"
                        f" const hooks = await m.GravitasPlugin({{directory:{json.dumps(directory)}}});"
                        f" const fixture = {json.dumps(fixture)};"
                        " await hooks['tool.execute.before'](fixture.before.input, fixture.before.output);"
                        " await hooks['tool.execute.after'](fixture.after.input, fixture.after.output);"
                        "});"
                    )
                    result = self.run_node(script, env=env)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    rows = [json.loads(line) for line in
                            (Path(directory) / ".gravitas" / "opencode-reads.jsonl").read_text().splitlines()]
                    self.assertEqual(
                        [(row["session"], row["call_id"], row["file"]) for row in rows],
                        [("fixture-session", fixture["before"]["input"]["callID"], "a.py")],
                    )

    def test_versioned_v2_fixture_requires_correlated_completed_read(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")
        if os.name == "nt":
            self.skipTest("mock executable PATH fixture is Unix-specific")
        shim = ADAPTER / "plugin" / "gravitas-v2.js"
        fixture = json.loads(OPENCODE_V2_FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(fixture["version"], "2.2.5")
        self.assertEqual(fixture["api"], "v2")
        self.assertEqual(fixture["provenance"]["kind"], "source-derived-contract")
        self.assertIn("packages/plugin/src/promise/tool.ts", fixture["provenance"]["source"])
        self.assertIn("not a live", fixture["provenance"]["note"])
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "a.py").write_text("read content")
            env, _ = self.install_mock_guard(Path(directory))
            script = (
                f"import({json.dumps(shim.as_uri())}).then(async m => {{"
                f" const fixture={json.dumps(fixture)}; const hooks={{}};"
                f" await m.default.setup({{location:{{directory:{json.dumps(directory)}}},"
                " tool:{hook:async(name, callback)=>{hooks[name]=callback;}}});"
                " const before=hooks['execute.before']; const after=hooks['execute.after'];"
                " await before(fixture.before); await after(fixture.after);"
                " await before(fixture.after_error); await after(fixture.after_error);"
                " await before(fixture.before); await after({...fixture.after,id:'wrong-call'});"
                " await before(fixture.before); await after({...fixture.after,input:{filePath:'b.py'}});"
                "}).catch(error=>{console.error(error.stack);process.exitCode=1;});"
            )
            result = self.run_node(script, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = [json.loads(line) for line in
                    (Path(directory) / ".gravitas" / "opencode-reads.jsonl").read_text().splitlines()]
            self.assertEqual([(row["session"], row["call_id"], row["file"]) for row in rows],
                             [("fixture-session", "fixture-call-v225", "a.py")])

    def test_v2_shell_and_patch_aliases_use_guard_and_persist_redacted_intents(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")
        if os.name == "nt":
            self.skipTest("mock executable PATH fixture is Unix-specific")
        shim = ADAPTER / "plugin" / "gravitas-v2.js"
        with tempfile.TemporaryDirectory() as directory:
            env, guard_log = self.install_mock_guard(Path(directory))
            script = (
                f"import({json.dumps(shim.as_uri())}).then(async m => {{"
                f" const hooks={{}}; await m.default.setup({{location:{{directory:{json.dumps(directory)}}},"
                " tool:{hook:async(name,callback)=>{hooks[name]=callback;}}});"
                " await hooks['execute.before']({tool:'shell',sessionID:'s',id:'shell-call',input:{command:'echo token=hidden'}});"
                " await hooks['execute.after']({tool:'shell',sessionID:'s',id:'shell-call',input:{command:'echo token=hidden'},status:'completed',result:{}});"
                " await hooks['execute.before']({tool:'patch',sessionID:'s',id:'patch-call',input:{patchText:'*** Begin Patch\\n*** Update File: a.py\\n@@\\n-x\\n+y\\n*** End Patch'}});"
                " try { await hooks['execute.before']({tool:'custom',sessionID:'s',id:'bad-call',input:{}});"
                "   throw new Error('unknown V2 tool was allowed'); }"
                " catch (error) { if (!error.message.includes('unsupported OpenCode V2 tool')) throw error; }"
                "}).catch(error=>{console.error(error.stack);process.exitCode=1;});"
            )
            result = self.run_node(script, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = [json.loads(line) for line in
                    (Path(directory) / ".gravitas" / "opencode-completions.jsonl").read_text().splitlines()]
            self.assertEqual([(row["tool"], row["call_id"]) for row in rows],
                             [("bash", "shell-call"), ("apply_patch", "patch-call")])
            self.assertNotIn("hidden", json.dumps(rows[0]["args"]))
            self.assertEqual(rows[1]["args"]["paths"], ["a.py"])
            guarded = [json.loads(line) for line in guard_log.read_text().splitlines()]
            self.assertEqual([row["tool"] for row in guarded], ["run_command", "write_to_file"])

    def test_apply_patch_checks_every_add_update_delete_and_move_path(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")
        if os.name == "nt":
            self.skipTest("mock executable PATH fixture is Unix-specific")
        fixture = json.loads(OPENCODE_V1_FIXTURE.read_text(encoding="utf-8"))["apply_patch"]
        shim = ADAPTER / "plugin" / "gravitas.js"
        with tempfile.TemporaryDirectory() as directory:
            env, guard_log = self.install_mock_guard(Path(directory), deny_after=4)
            script = (
                f"import({json.dumps(shim.as_uri())}).then(async m => {{"
                f" const hooks = await m.GravitasPlugin({{directory:{json.dumps(directory)}}});"
                f" const patch = {json.dumps(fixture['before'])};"
                " try { await hooks['tool.execute.before'](patch.input,patch.output);"
                "   throw new Error('fourth target was not denied'); }"
                " catch (error) { if (!error.message.includes('test deny')) throw error; }"
                "});"
            )
            result = self.run_node(script, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            targets = [json.loads(line)["args"]["TargetFile"] for line in guard_log.read_text().splitlines()]
            self.assertEqual(targets, ["src/new.py", "src/current.py", "src/moved.py", "src/old.py"])
            self.assertFalse((Path(directory) / ".gravitas" / "opencode-completions.jsonl").exists())

    def test_apply_patch_malformed_header_is_denied_before_guard(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")
        if os.name == "nt":
            self.skipTest("mock executable PATH fixture is Unix-specific")
        shim = ADAPTER / "plugin" / "gravitas.js"
        with tempfile.TemporaryDirectory() as directory:
            env, guard_log = self.install_mock_guard(Path(directory))
            script = (
                f"import({json.dumps(shim.as_uri())}).then(async m => {{"
                f" const hooks = await m.GravitasPlugin({{directory:{json.dumps(directory)}}});"
                " try { await hooks['tool.execute.before']({tool:'apply_patch',sessionID:'s',callID:'c'},"
                " {args:{patchText:'*** Begin Patch\\n*** Rename File: a.py\\n*** End Patch'}});"
                "   throw new Error('malformed patch was not denied'); }"
                " catch (error) { if (!error.message.includes('unsupported file header')) throw error; }"
                "});"
            )
            result = self.run_node(script, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(guard_log.exists())

    def test_mutation_intent_persistence_failure_denies_before_execution(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")
        if os.name == "nt":
            self.skipTest("directory symlink behavior differs on Windows")
        shim = ADAPTER / "plugin" / "gravitas.js"
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as external:
            root = Path(directory)
            (root / ".gravitas").symlink_to(external, target_is_directory=True)
            env, _ = self.install_mock_guard(root)
            script = (
                f"import({json.dumps(shim.as_uri())}).then(async m => {{"
                f" const hooks = await m.GravitasPlugin({{directory:{json.dumps(directory)}}});"
                " try { await hooks['tool.execute.before']({tool:'write',sessionID:'s',callID:'c'},"
                " {args:{filePath:'a.py'}}); throw new Error('intent failure was not denied'); }"
                " catch (error) { if (!error.message.includes('intent could not be persisted')) throw error; }"
                "});"
            )
            result = self.run_node(script, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((Path(external) / "opencode-completions.jsonl").exists())

    def test_payload_matrix_accepts_both_args_locations_and_session_id_casings(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")
        if os.name == "nt":
            self.skipTest("fake executable PATH fixture is Unix-specific")
        shim = ADAPTER / "plugin" / "gravitas.js"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env, guard_log = self.install_mock_guard(root)
            script = (
                f"import({json.dumps(shim.as_uri())}).then(async m => {{"
                f" const hooks = await m.GravitasPlugin({{directory:{json.dumps(directory)}}});"
                " const warnings = []; console.warn = value => warnings.push(value);"
                " const keys = ['sessionID', 'sessionId', 'session_id'];"
                " const tools = ['grep'];"
                " for (const tool of tools) for (const location of ['input', 'output'])"
                " for (const key of keys) {"
                "   const input = {tool, callID:'call-1'}; const output = {};"
                "   input[key] = location + '-' + key;"
                "   if (location === 'input') input.args = {payload: location};"
                "   else output.args = {payload: location};"
                "   await hooks['tool.execute.before'](input, output);"
                " }"
                " console.log(JSON.stringify(warnings));"
                "}).catch(error => { console.error(error.stack); process.exitCode = 1; });"
            )
            result = self.run_node(script, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            warnings = json.loads(result.stdout)
            self.assertEqual(warnings, [])
            envelopes = [json.loads(line) for line in guard_log.read_text().splitlines()]
            self.assertEqual(len(envelopes), 6)
            self.assertEqual(
                {entry["conversation_id"] for entry in envelopes},
                {f"{location}-{key}" for location in ("input", "output")
                 for key in ("sessionID", "sessionId", "session_id")},
            )
            self.assertEqual(
                {entry["args"]["payload"] for entry in envelopes},
                {"input", "output"},
            )
            self.assertEqual({entry["tool"] for entry in envelopes}, {"grep_search"})

    def test_unknown_tools_are_denied_before_guard(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")
        if os.name == "nt":
            self.skipTest("mock executable PATH fixture is Unix-specific")
        shim = ADAPTER / "plugin" / "gravitas.js"
        with tempfile.TemporaryDirectory() as directory:
            env, guard_log = self.install_mock_guard(Path(directory))
            script = (
                f"import({json.dumps(shim.as_uri())}).then(async m => {{"
                f" const hooks = await m.GravitasPlugin({{directory:{json.dumps(directory)}}});"
                " const denied=[];"
                " for (const tool of ['task','skill','host_custom_tool','mcp_tool']) {"
                " try { await hooks['tool.execute.before']({tool,sessionID:'s',callID:tool},"
                " {args:{payload:'x'}}); throw new Error('unsupported tool was allowed'); }"
                " catch (error) { if (!error.message.includes('unsupported OpenCode tool')) throw error; denied.push(tool); }"
                " }"
                " console.log(JSON.stringify(denied));"
                "});"
            )
            result = self.run_node(script, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), ["task", "skill", "host_custom_tool", "mcp_tool"])
            self.assertFalse(guard_log.exists())

    def test_unknown_payload_shape_and_conflicting_session_aliases_fail_loudly(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")
        shim = ADAPTER / "plugin" / "gravitas.js"
        script = (
            f"import({json.dumps(shim.as_uri())}).then(async m => {{"
            " const hooks = await m.GravitasPlugin({directory:process.cwd()});"
            " const errors = [];"
            " for (const input of ["
                "   {tool:'read', sessionID:'s'},"
            "   {tool:'read', sessionID:'s', session_id:'other', callID:'c', args:{filePath:'a'}}"
            " ]) { try { await hooks['tool.execute.before'](input, {}); }"
            "   catch (error) { errors.push(error.message); } }"
            " console.log(JSON.stringify(errors));"
            "}).catch(error => { console.error(error.stack); process.exitCode = 1; });"
        )
        result = self.run_node(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        errors = json.loads(result.stdout)
        self.assertEqual(len(errors), 2)
        self.assertIn("callID", errors[0])
        self.assertIn("session", errors[1])

if __name__ == "__main__":
    unittest.main()
