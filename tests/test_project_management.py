"""Project lifecycle operations preserve user-owned files."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from gravitas_manage import MANIFEST, load_manifest, manage, record_initialized, render_source

ROOT = Path(__file__).resolve().parents[1]


class ProjectManagementTests(unittest.TestCase):
    def cli(self, *args):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "gravitas_cli.py"), *args],
                                cwd=ROOT, capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    def test_init_and_uninstall_preserve_existing_and_modified_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            existing = root / ".agents/skills/gravitas/SKILL.md"
            existing.parent.mkdir(parents=True)
            existing.write_text("user skill", encoding="utf-8")
            self.cli("init", "--host", "antigravity", "--root", directory)
            files = load_manifest(root)
            self.assertNotIn(".agents/skills/gravitas/SKILL.md", files)
            modified = root / next(iter(files))
            modified.write_text("user edit", encoding="utf-8")
            plan = self.cli("uninstall", "--root", directory)
            self.assertTrue(plan["actions"])
            self.assertTrue((root / MANIFEST).exists())
            applied = self.cli("uninstall", "--root", directory, "--apply")
            self.assertTrue(any(item["reason"] == "modified" for item in applied["skipped"]))
            self.assertEqual(existing.read_text(encoding="utf-8"), "user skill")
            self.assertEqual(modified.read_text(encoding="utf-8"), "user edit")

    def test_upgrade_only_replaces_unchanged_managed_files(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root, source = base / "project", base / "source"
            relative = ".agents/skills/gravitas/SKILL.md"
            target = root / relative
            template = source / "skills/gravitas/SKILL.md"
            target.parent.mkdir(parents=True)
            template.parent.mkdir(parents=True)
            target.write_bytes(b"old")
            template.write_bytes(b"new")
            record_initialized(root, [{"installed": [str(target)]}])
            self.assertEqual(manage(root, source, "upgrade")["actions"][0]["action"], "replace")
            self.assertEqual(target.read_bytes(), b"old")
            manage(root, source, "upgrade", apply=True)
            self.assertEqual(target.read_bytes(), b"new")
            self.assertEqual(manage(root, source, "upgrade")["actions"], [])
            target.write_bytes(b"user change")
            self.assertEqual(manage(root, source, "upgrade", apply=True)["skipped"][0]["reason"], "modified")
            self.assertEqual(target.read_bytes(), b"user change")

    def test_host_stack_skills_are_managed_without_adopting_user_files(self):
        for host, directory in (("antigravity", ".agents"), ("claude-code", ".claude")):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / "pyproject.toml").write_text("[project]\nname = \"demo\"\n", encoding="utf-8")
                (root / "package.json").write_text("{}\n", encoding="utf-8")
                (root / "go.mod").write_text("module example.com/demo\n", encoding="utf-8")
                (root / "Cargo.toml").write_text("[package]\nname = \"demo\"\n", encoding="utf-8")
                existing = root / directory / "skills/gravitas-go/SKILL.md"
                existing.parent.mkdir(parents=True)
                existing.write_text("User-owned Go instructions\n", encoding="utf-8")
                self.assertTrue(self.cli("init", "--host", host, "--root", temporary)["ok"])
                files = load_manifest(root)
                python_skill = f"{directory}/skills/gravitas-python/SKILL.md"
                ts_skill = f"{directory}/skills/gravitas-typescript/SKILL.md"
                rust = f"{directory}/skills/gravitas-rust/SKILL.md"
                core = f"{directory}/skills/gravitas/SKILL.md"
                self.assertIn(python_skill, files)
                self.assertIn(ts_skill, files)
                self.assertIn(rust, files)
                self.assertIn(core, files)
                self.assertNotIn(f"{directory}/skills/gravitas-go/SKILL.md", files)
                (root / rust).write_text("Local Rust edits\n", encoding="utf-8")
                settings = root / ".claude/settings.json"
                settings_before = settings.read_bytes() if settings.exists() else None
                result = self.cli("uninstall", "--root", temporary, "--apply")
                self.assertIn({"path": rust, "reason": "modified"}, result["skipped"])
                self.assertFalse((root / core).exists())
                self.assertFalse((root / python_skill).exists())
                self.assertFalse((root / ts_skill).exists())
                self.assertEqual(existing.read_text(encoding="utf-8"), "User-owned Go instructions\n")
                self.assertEqual((root / rust).read_text(encoding="utf-8"), "Local Rust edits\n")
                if settings_before is not None:
                    self.assertEqual(settings.read_bytes(), settings_before)
                    self.assertTrue((root / ".gravitas/claude-code-contract.json").is_file())

    def test_python_and_typescript_stack_skill_upgrade_uses_matching_template(self):
        for directory, skill in (
            (".agents", "gravitas-python"),
            (".agents", "gravitas-typescript"),
            (".claude", "gravitas-python"),
            (".claude", "gravitas-typescript"),
        ):
            with self.subTest(directory=directory, skill=skill), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                root, source = base / "project", base / "source"
                relative = f"{directory}/skills/{skill}/SKILL.md"
                target, template = root / relative, source / f"skills/{skill}/SKILL.md"
                target.parent.mkdir(parents=True)
                template.parent.mkdir(parents=True)
                target.write_bytes(b"old")
                template.write_bytes(b"updated")
                record_initialized(root, [{"installed": [str(target)]}])
                result = manage(root, source, "upgrade", apply=True)
                self.assertEqual(result["actions"], [{"path": relative, "action": "replace"}])
                self.assertEqual(target.read_bytes(), b"updated")
                self.assertEqual(manage(root, source, "upgrade")["actions"], [])

    def test_claude_stack_skill_upgrade_uses_matching_template(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root, source = base / "project", base / "source"
            relative = ".claude/skills/gravitas-go/SKILL.md"
            target, template = root / relative, source / "skills/gravitas-go/SKILL.md"
            target.parent.mkdir(parents=True)
            template.parent.mkdir(parents=True)
            target.write_bytes(b"old")
            template.write_bytes(b"updated")
            record_initialized(root, [{"installed": [str(target)]}])
            result = manage(root, source, "upgrade", apply=True)
            self.assertEqual(result["actions"], [{"path": relative, "action": "replace"}])
            self.assertEqual(target.read_bytes(), b"updated")
            self.assertEqual(manage(root, source, "upgrade")["actions"], [])

    def test_invalid_manifest_cannot_target_outside_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / MANIFEST
            manifest.parent.mkdir()
            manifest.write_text(json.dumps({"version": 1, "files": {
                "../outside": {"api": "v1", "sha256": "0" * 64}}}), encoding="utf-8")
            with self.assertRaises(ValueError):
                manage(root, ROOT, "uninstall", apply=True)

    def test_init_rejects_symlink_targets_before_writing(self):
        from gravitas_init import init_antigravity, init_opencode

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root, outside = base / "project", base / "outside"
            root.mkdir()
            outside.mkdir()
            try:
                (root / ".agents").symlink_to(outside, target_is_directory=True)
            except OSError:
                self.skipTest("symlinks unavailable")
            self.assertFalse(init_antigravity(root, source_root=ROOT)["ok"])
            self.assertFalse(init_opencode(root, source_root=ROOT)["ok"])
            self.assertEqual(list(outside.iterdir()), [])

    def test_uninstall_removes_new_agents_file_but_keeps_preexisting_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agents = root / "AGENTS.md"
            agents.write_text("User rules\n", encoding="utf-8")
            self.cli("init", "--host", "opencode", "--root", directory)
            manifest = load_manifest(root)
            self.assertNotIn("AGENTS.md", manifest)
            self.cli("uninstall", "--root", directory, "--apply")
            text = agents.read_text(encoding="utf-8")
            self.assertIn("User rules", text)
            self.assertIn("GRAVITAS-OPENCODE-START", text)

    def test_generated_agents_upgrade_uses_platform_newlines(self):
        source = b"line one\r\nline two\rline three\n"
        expected_lines = [b"# Project Instructions", b"", b"line one", b"line two", b"line three", b""]
        for separator in ("\n", "\r\n"):
            with self.subTest(separator=repr(separator)), patch("gravitas_manage.os.linesep", separator):
                self.assertEqual(render_source(source, "instructions"), separator.encode().join(expected_lines))
