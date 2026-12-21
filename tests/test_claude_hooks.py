"""Exercise the installed Claude hook protocol through the public CLI."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ClaudeHookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cli("init", "--host", "claude-code", "--root", str(self.root))

    def cli(self, *args, payload=None):
        result = subprocess.run(
            [sys.executable, str(ROOT / "gravitas_cli.py"), *args],
            cwd=self.root, input=json.dumps(payload) if payload is not None else None,
            capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    def hook(self, event, tool, args, session="one", **extra):
        return self.cli("claude-hook", "--event", event, payload={
            "cwd": str(self.root), "session_id": session, "tool_name": tool,
            "tool_input": args, **extra})

    def decision(self, result):
        return result.get("hookSpecificOutput", {}).get("permissionDecision", "allow")

    def test_read_before_edit_is_session_and_content_bound(self):
        target = self.root / "file.txt"
        target.write_text("first")
        args = {"file_path": str(target)}
        self.assertEqual(self.decision(self.hook("pre", "Edit", args)), "deny")
        self.hook("post", "Read", args, tool_response={"is_error": True})
        self.assertEqual(self.decision(self.hook("pre", "Edit", args)), "deny")
        self.hook("post", "Read", args, tool_response={"content": "first"})
        self.assertEqual(self.decision(self.hook("pre", "Edit", args)), "allow")
        self.assertEqual(self.decision(self.hook("pre", "Edit", args, session="two")), "deny")
        target.write_text("changed")
        self.assertEqual(self.decision(self.hook("pre", "Edit", args)), "deny")

    def test_contract_scope_and_read_only_mode(self):
        contract = self.root / ".gravitas/claude-code-contract.json"
        data = json.loads(contract.read_text())
        data["allowed_write_scope"] = ["src"]
        contract.write_text(json.dumps(data))
        self.assertEqual(self.decision(self.hook("pre", "Write", {"file_path": "outside.txt"})), "deny")
        self.assertEqual(self.decision(self.hook("pre", "Write", {"file_path": "src/new.txt"})), "allow")
        data["mode"] = "review"
        contract.write_text(json.dumps(data))
        self.assertEqual(self.decision(self.hook("pre", "Write", {"file_path": "src/new.txt"})), "deny")

    def test_invalid_payload_and_missing_contract_fail_closed(self):
        self.assertEqual(self.decision(self.cli("claude-hook", "--event", "pre", payload={})), "deny")
        (self.root / ".gravitas/claude-code-contract.json").unlink()
        self.assertEqual(self.decision(self.hook("pre", "Write", {"file_path": "new.txt"})), "deny")
        self.assertEqual(self.decision(self.hook("pre", "Read", {"file_path": "new.txt"})), "allow")

    def test_settings_preserved_and_idempotent(self):
        path = self.root / ".claude/settings.json"
        settings = json.loads(path.read_text())
        settings["theme"] = "dark"
        settings["hooks"]["PreToolUse"].insert(0, {"matcher": "Other", "hooks": []})
        path.write_text(json.dumps(settings))
        result = self.cli("init", "--host", "claude-code", "--root", str(self.root))
        self.assertTrue(result["ok"])
        self.assertEqual(json.loads(path.read_text()), settings)

    def test_invalid_settings_do_not_install_partial_scaffold(self):
        path = self.root / ".claude/settings.json"
        path.write_text("{invalid")
        other = self.root / "other"
        other.mkdir()
        (other / ".claude").mkdir()
        (other / ".claude/settings.json").write_text("{invalid")
        result = subprocess.run([sys.executable, str(ROOT / "gravitas_cli.py"), "init",
                                 "--host", "claude-code", "--root", str(other)],
                                cwd=self.root, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((other / "CLAUDE.md").exists())
        self.assertFalse((other / ".claude/skills").exists())
        self.assertEqual((other / ".claude/settings.json").read_text(), "{invalid")

    def test_replaces_only_broken_legacy_hooks(self):
        path = self.root / ".claude/settings.json"
        settings = {"hooks": {"PreToolUse": [{
            "matcher": "Bash|Edit|Write|MultiEdit",
            "hooks": [{"type": "command", "command": "gravitas guard --phase pre_tool"},
                      {"type": "command", "command": "custom-hook"}]}]}}
        path.write_text(json.dumps(settings))
        self.cli("init", "--host", "claude-code", "--root", str(self.root))
        groups = json.loads(path.read_text())["hooks"]["PreToolUse"]
        self.assertEqual(groups[0]["hooks"], [{"type": "command", "command": "custom-hook"}])
        self.assertEqual(groups[1]["hooks"][0]["command"], "gravitas claude-hook --event pre")


if __name__ == "__main__":
    unittest.main()
