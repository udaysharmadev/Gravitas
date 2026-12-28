"""Context Engine tests: repo graph, retrieval, elision, summaries."""
import json
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / "plugins/gravitas-antigravity/scripts"
sys.path.insert(0, str(SCRIPTS))

import test_runtime
import gravitas_repo
from gravitas_context import (
    compile_context,
    disclose_file,
    disclose_output,
    elide_output,
    estimate_tokens,
    summarize_session,
    task_state_reminder,
)
from gravitas_repo import context_for, get_index, rank_related
from impact_graph import verification_context

MODULE = "def connect(dsn):\n    return dsn\n"
CONSUMER = "from module import connect\nconnect('x')\n"
TEST_MODULE = "from module import connect\ndef test_c():\n    assert connect('x') == 'x'\n"
UNRELATED = "def other():\n    return 1\n"


def make_repo():
    temp = tempfile.TemporaryDirectory()
    root = Path(temp.name)
    (root / "module.py").write_text(MODULE)
    (root / "consumer.py").write_text(CONSUMER)
    (root / "test_module.py").write_text(TEST_MODULE)
    (root / "unrelated.py").write_text(UNRELATED)
    (root / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    return temp, root


def write_lf(path, text):
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)


class RepoGraphTests(unittest.TestCase):
    def test_symbols_imports_and_edges(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        index = get_index(root, refresh=False)
        module = index["files"]["module.py"]
        self.assertIn("connect", module["symbols"])
        self.assertIn("consumer.py", module["imported_by"])
        self.assertIn("test_module.py", module["imported_by"])
        self.assertIn("consumer.py", module["callers"])
        self.assertIn("test_module.py", module["tested_by"])
        self.assertNotIn("unrelated.py", module["callers"])
        self.assertEqual(module["configured_by"], ["pyproject.toml"])

    def test_nested_index_paths_use_posix_separators(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        nested = root / "src"
        nested.mkdir()
        write_lf(nested / "module.py", "def nested():\n    return 1\n")
        write_lf(nested / "pyproject.toml", "[project]\nname = 'nested'\n")

        index = get_index(root, refresh=False)
        self.assertIn("src/module.py", index["files"])
        self.assertIn("src/pyproject.toml", index["files"]["src/module.py"]["configured_by"])

        write_lf(nested / "added.py", "def fresh():\n    return 2\n")
        refreshed = get_index(root, refresh=True)
        self.assertIn("src/added.py", refreshed["files"])

    def test_ranked_reasons(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        ranked = {entry["path"]: entry for entry in rank_related(get_index(root, refresh=False), "module.py")}
        self.assertIn("imports-target", ranked["consumer.py"]["reasons"])
        self.assertIn("covers-target", ranked["test_module.py"]["reasons"])
        self.assertGreater(ranked["consumer.py"]["score"], 0)
        # same-directory is a weak signal: unrelated ranks below real relations
        self.assertLess(ranked["unrelated.py"]["score"], ranked["consumer.py"]["score"])

    def test_progressive_disclosure_grows(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        index = get_index(root, refresh=False)
        target = context_for(index, ["module.py"], "target")
        dependency = context_for(index, ["module.py"], "dependency")
        subsystem = context_for(index, ["module.py"], "subsystem")
        self.assertEqual(target["files"], ["module.py"])
        self.assertIn("consumer.py", dependency["files"])
        self.assertIn("test_module.py", dependency["files"])
        self.assertTrue(set(dependency["files"]) <= set(subsystem["files"]))
        self.assertLessEqual(len(subsystem["files"]), 60)

    def test_index_cache_refreshes_on_change(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        index = get_index(root, refresh=False)
        self.assertNotIn("added.py", index["files"])
        (root / "added.py").write_text("def fresh():\n    return 2\n")
        refreshed = get_index(root, refresh=True)
        self.assertIn("added.py", refreshed["files"])
        self.assertIn("fresh", refreshed["files"]["added.py"]["symbols"])

    def test_file_limit_is_reported_on_build_and_cleared_on_refresh(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        with patch.object(gravitas_repo, "MAX_FILES", 2):
            index = get_index(root)
            self.assertEqual(len(index["files"]), 2)
            self.assertIn({"reason": "source-file-limit"}, index["limitations"])
            self.assertIn({"reason": "source-file-limit"}, get_index(root)["limitations"])
            self.assertIn({"reason": "source-file-limit"},
                          verification_context(root, ["consumer.py"])["index_limitations"])
        with patch.object(gravitas_repo, "MAX_FILES", 4):
            self.assertNotIn({"reason": "source-file-limit"}, get_index(root)["limitations"])
        self.assertNotIn({"reason": "source-file-limit"}, get_index(root)["limitations"])

    def test_old_index_cache_is_rebuilt_with_completeness_metadata(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        cache = root / ".gravitas" / "repo-index.json"
        cache.parent.mkdir()
        cache.write_text(json.dumps({"version": 1, "root": str(root.resolve()), "files": {}}))
        index = get_index(root, refresh=False)
        self.assertIn("module.py", index["files"])
        self.assertEqual(index["limitations"], [])

    def test_corrupted_index_cache_is_rebuilt(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        valid = get_index(root)
        cache = root / ".gravitas" / "repo-index.json"
        cases = [
            b"{\"version\":", b"\xff",
            json.dumps({**valid, "files": []}).encode(),
            json.dumps({**valid, "files": {"module.py": None}}).encode(),
            json.dumps({**valid, "limitations": [None]}).encode(),
            json.dumps({**valid, "files": {"../outside.py": valid["files"]["module.py"]}}).encode(),
            json.dumps({**valid, "files": {"module.py": {**valid["files"]["module.py"], "imports": 1}}}).encode(),
        ]
        for data in cases:
            with self.subTest(data=data[:80]):
                cache.write_bytes(data)
                rebuilt = get_index(root, refresh=False)
                self.assertIn("connect", rebuilt["files"]["module.py"]["symbols"])
                self.assertEqual(rebuilt["limitations"], [])

    def test_failed_cache_replace_preserves_previous_complete_index(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        original = get_index(root)
        cache = root / ".gravitas" / "repo-index.json"
        with patch.object(gravitas_repo.os, "replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                gravitas_repo.save_index(root, {**original, "files": {}})
        self.assertEqual(json.loads(cache.read_text()), original)
        self.assertEqual(list(cache.parent.glob(".repo-index.json.*")), [])

    def test_unreadable_and_large_sources_are_reported_and_recovered(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        large = root / "large.py"
        large.write_text("x" * 1_000_001)
        original = Path.read_bytes

        def failing_read(path, *args, **kwargs):
            if path.name == "module.py":
                raise PermissionError("unreadable")
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_bytes", failing_read):
            index = get_index(root)
        self.assertIn({"reason": "source-unreadable", "path": "module.py"}, index["limitations"])
        self.assertIn({"reason": "source-too-large", "path": "large.py"}, index["limitations"])
        self.assertEqual(index["files"]["module.py"]["symbols"], [])
        large.write_text("def small():\n    pass\n")
        refreshed = get_index(root)
        self.assertEqual(refreshed["limitations"], [])
        self.assertIn("connect", refreshed["files"]["module.py"]["symbols"])

    def test_index_excludes_external_symlinks_and_refresh_drops_retargeted_link(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        external = Path(outside.name) / "external.py"
        external.write_text("def private_symbol():\n    pass\n")
        link = root / "linked.py"
        try:
            link.symlink_to(external)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        index = get_index(root)
        self.assertNotIn("linked.py", index["files"])
        self.assertNotIn("private_symbol", json.dumps(index))

        link.unlink()
        link.symlink_to(root / "module.py")
        index = get_index(root)
        self.assertIn("linked.py", index["files"])
        link.unlink()
        link.symlink_to(external)
        index = get_index(root)
        self.assertNotIn("linked.py", index["files"])
        self.assertNotIn("private_symbol", json.dumps(index))

    def test_co_changed_from_git_history(self):
        if shutil.which("git") is None:
            self.skipTest("git not available")
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        env = {"GIT_CONFIG_NOSYSTEM": "1", "HOME": str(root)}
        subprocess.run(["git", "init", "-q"], cwd=root, check=True, env=env)
        subprocess.run(["git", "config", "user.email", "t@t"], cwd=root, check=True, env=env)
        subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True, env=env)
        subprocess.run(["git", "add", "module.py", "consumer.py"], cwd=root, check=True, env=env)
        subprocess.run(["git", "commit", "-qm", "one"], cwd=root, check=True, env=env)
        subprocess.run(["git", "add", "module.py", "consumer.py"], cwd=root, check=True, env=env)
        subprocess.run(["git", "commit", "--allow-empty", "-qm", "two"], cwd=root, check=True, env=env)
        index = get_index(root, refresh=False)
        self.assertIn("consumer.py", index["files"]["module.py"]["co_changed"])

    def test_repo_under_excluded_ancestor_dir_still_indexes(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "build" / "my-repo"
            (repo / "src").mkdir(parents=True)
            write_lf(repo / "src" / "module.py", MODULE)
            (repo / "build").mkdir()
            write_lf(repo / "build" / "generated.py", "def generated():\n    return 0\n")
            index = get_index(repo, refresh=False)
            self.assertIn("src/module.py", index["files"])
            self.assertNotIn("build/generated.py", index["files"])
            scout = gravitas_repo.scout_context(repo, ["src/module.py"])
            self.assertEqual(scout["status"], "ok")


class ElisionTests(unittest.TestCase):
    def test_short_text_untouched(self):
        result = elide_output("a\nb\n", budget_lines=60)
        self.assertFalse(result["elided"])
        self.assertEqual(result["text"], "a\nb\n")

    def test_elision_keeps_errors_and_reports_drop(self):
        lines = [f"line {i}" for i in range(200)]
        lines[100] = "FAILED tests/test_x.py::test_y - assert 1 == 2"
        lines[150] = "Error: something broke"
        result = elide_output("\n".join(lines), budget_lines=60)
        self.assertTrue(result["elided"])
        self.assertIn("FAILED tests/test_x.py::test_y", result["text"])
        self.assertIn("Error: something broke", result["text"])
        self.assertIn("elided", result["text"])
        self.assertGreater(result["dropped_lines"], 100)

    def test_digest_stable(self):
        text = "\n".join(f"line {i}" for i in range(100))
        self.assertEqual(elide_output(text)["sha256"], elide_output(text)["sha256"])


class SummaryTests(unittest.TestCase):
    def init(self, cwd, contract):
        result = test_runtime.run_script(
            "init_session.py", None, "--task-id", "t",
            "--contract-json", json.dumps(contract), cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        return cwd / ".gravitas/sessions/t"

    def test_context_docs_describe_provenance_and_snapshot_limits(self):
        docs = (ROOT / "docs/concepts.md").read_text(encoding="utf-8")
        self.assertIn("provenance manifest", docs)
        self.assertIn("retrieval-index digest", docs)
        self.assertIn("not an atomic snapshot", docs)

    def test_summary_preserves_identifiers(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cwd = Path(temp.name)
        session = self.init(cwd, {
            "mode": "implement", "objective": "fix login redirect",
            "acceptance_criteria": [{"id": "AC-login", "statement": "login redirects to /home"}],
            "allowed_write_scope": ["src/auth/"],
        })
        (session / "state.json").write_text(json.dumps({
            "phase": "verify", "read_files": ["src/auth/login.py"],
            "files_touched": ["src/auth/login.py"],
            "decisions": [{"action": "patch login", "reason": "redirect target wrong"}],
            "next_action": "run pytest src/auth/ -q",
        }))
        (session / "coverage.json").write_text(json.dumps({"AC-login": "PASS"}))
        (session / "failures.jsonl").write_text(json.dumps({
            "tool": "run_command", "fingerprint": "abc123",
            "error": "pytest exit 1: src/auth/login.py:42 AssertionError"}) + "\n")
        summary = summarize_session(session)
        self.assertEqual(summary["objective"], "fix login redirect")
        self.assertEqual(summary["acceptance_criteria"]["AC-login"]["status"], "PENDING")
        self.assertEqual(summary["acceptance_criteria"]["AC-login"]["statement"],
                          "login redirects to /home")
        self.assertEqual(summary["allowed_scope"], ["src/auth/"])
        self.assertEqual(summary["next_action"], "run pytest src/auth/ -q")
        self.assertEqual(len(summary["failed_approaches"]), 1)
        self.assertIn("src/auth/login.py:42", summary["failed_approaches"][0]["cause"])

    def test_resume_includes_summary(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cwd = Path(temp.name)
        session = self.init(cwd, {"mode": "implement", "objective": "x"})
        result = test_runtime.run_script(
            "resume_session.py", None, "--session-dir", str(session), cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        context = json.loads(result.stdout)
        self.assertEqual(context["summary"]["objective"], "x")
        self.assertIn("acceptance_criteria", context["summary"])
        self.assertIn("failed_approaches", context["summary"])

    def test_context_summary_rejects_ledger_change_after_capture(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        session = self.init(Path(temp.name), {
            "mode": "implement", "objective": "snapshot recovery",
            "acceptance_criteria": [{"id": "AC1", "statement": "retain exact evidence"}],
        })
        snapshot = {
            "contract": json.loads((session / "contract.json").read_text()),
            "state": json.loads((session / "state.json").read_text()),
            "evidence": [], "failures": [],
            "evidence_bytes": (session / "evidence.jsonl").read_bytes(),
        }

        def change_ledger(session_dir):
            (session_dir / "evidence.jsonl").write_bytes(b"changed after snapshot\n")
            return True, "chain valid"

        with patch("evidence_chain.verify_with_anchor", side_effect=change_ledger):
            summary = summarize_session(session, snapshot=snapshot)
        self.assertFalse(summary["evidence_integrity"]["valid"])
        self.assertEqual(summary["evidence_integrity"]["reason"],
                         "evidence ledger changed during context compilation")

    def test_direct_summary_rejects_ledger_change_during_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = self.init(Path(tmp), {
                "mode": "implement", "objective": "resume safely",
                "acceptance_criteria": [{"id": "AC1", "statement": "pass"}],
            })

            def change_ledger(session_dir):
                (session_dir / "evidence.jsonl").write_bytes(b"new ledger head\n")
                return True, "chain valid"

            with patch("evidence_chain.verify_with_anchor", side_effect=change_ledger):
                summary = summarize_session(session)
            self.assertFalse(summary["evidence_integrity"]["valid"])
            self.assertEqual(summary["evidence_integrity"]["reason"],
                             "evidence ledger changed during context compilation")
            self.assertEqual(summary["acceptance_criteria"]["AC1"]["status"], "PENDING")

    def test_resume_recovers_interrupted_state_from_anchored_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            session = self.init(cwd, {
                "mode": "implement", "objective": "recover state",
                "acceptance_criteria": [{"id": "AC1", "statement": "verify change"}],
            })
            target = cwd / "source.py"
            target.write_text("value = 1\n")
            for name, args in (("view_file", {"AbsolutePath": str(target)}),
                               ("write_to_file", {"TargetFile": str(target)})):
                result = test_runtime.run_script("post_tool.py", {
                    "toolCall": {"name": name, "args": args}, "success": True,
                }, cwd=cwd)
                self.assertEqual(result.returncode, 0, result.stderr)
            (session / "state.json").write_text('{"phase":')
            result = test_runtime.run_script("resume_session.py", None, "--session-dir", str(session), cwd=cwd)
            self.assertEqual(result.returncode, 0, result.stderr)
            resumed = json.loads(result.stdout)
            self.assertTrue(resumed["summary"]["evidence_integrity"]["valid"])
            self.assertIn(str(target.resolve()), resumed["read_files"])
            self.assertIn(str(target.resolve()), resumed["files_touched"])
            self.assertEqual(resumed["pending_criteria"], ["AC1"])
            self.assertTrue(resumed["recovery_warnings"])

    def test_resume_refuses_corrupt_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            session = self.init(cwd, {"mode": "implement", "objective": "recover"})
            for contents in ('{"mode":', '[]', '{}'):
                with self.subTest(contents=contents):
                    (session / "contract.json").write_text(contents)
                    result = test_runtime.run_script("resume_session.py", None, "--session-dir", str(session), cwd=cwd)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("Cannot resume session", json.loads(result.stderr)["error"])

    def test_resume_only_accepts_anchored_failure_resolutions(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            session = self.init(cwd, {"mode": "implement", "objective": "recover failure"})
            failures = session / "failures.jsonl"
            failures.write_text("\n".join(json.dumps(entry) for entry in (
                {"fingerprint": "fp", "error": "original failure"},
                {"fingerprint": "fp", "resolved": True, "resolution_id": "forged", "reason": "invented"},
            )) + "\n")

            def resume():
                result = test_runtime.run_script("resume_session.py", None, "--session-dir", str(session), cwd=cwd)
                self.assertEqual(result.returncode, 0, result.stderr)
                return json.loads(result.stdout)["known_failures"]

            self.assertTrue(resume())
            home = str(cwd / ".test-user-home")
            env = {**os.environ, "HOME": home}
            if os.name == "nt":
                env["USERPROFILE"] = home
            result = subprocess.run([
                sys.executable, str(ROOT / "gravitas_cli.py"), "resolve-failure",
                "--session-dir", str(session), "--fingerprint", "fp",
                "--reason", "target corrected", "--file", "source.py",
            ], cwd=cwd, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(resume(), [])
            with failures.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"fingerprint": "fp", "error": "retry failed"}) + "\n")
            self.assertEqual(resume(), ["retry failed"])

    def test_resume_recomputes_freshness_and_rejects_invalid_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            command = [sys.executable, "-c", "pass"]
            session = self.init(cwd, {
                "mode": "implement", "objective": "verify recovery",
                "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
                "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
            })
            result = test_runtime.run_script("validator_runner.py", None, "--session-dir", str(session),
                                             "--validator-id", "unit", "--criterion-id", "AC1",
                                             "--", *command, cwd=cwd)
            self.assertEqual(result.returncode, 0, result.stderr)
            def resume():
                output = test_runtime.run_script("resume_session.py", None, "--session-dir", str(session), cwd=cwd)
                self.assertEqual(output.returncode, 0, output.stderr)
                return json.loads(output.stdout)
            before = resume()
            self.assertEqual(before["completed_criteria"], ["AC1"])
            self.assertTrue(before["summary"]["evidence_integrity"]["valid"])
            test_runtime.run_script("post_tool.py", {"toolCall": {"name": "write_to_file",
                                     "args": {"TargetFile": "changed.py"}}}, cwd=cwd)
            (session / "coverage.json").write_text(json.dumps({"AC1": "PASS"}))
            stale = resume()
            self.assertEqual(stale["completed_criteria"], [])
            self.assertEqual(stale["pending_criteria"], ["AC1"])
            self.assertEqual(stale["summary"]["acceptance_criteria"]["AC1"]["status"], "PENDING")
            with (session / "evidence.jsonl").open("a") as ledger:
                ledger.write("corrupt\n")
            broken = resume()
            self.assertFalse(broken["summary"]["evidence_integrity"]["valid"])
            self.assertEqual(broken["completed_criteria"], [])
            post = test_runtime.run_script("post_invocation.py", {}, cwd=cwd)
            self.assertEqual(post.returncode, 0, post.stderr)
            self.assertEqual(json.loads((session / "coverage.json").read_text()), {"AC1": "PENDING"})

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_resume_detects_external_source_edit_without_hook_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=cwd, check=True)
            (cwd / ".gitignore").write_text(".test-user-home/\n")
            target = cwd / "source.py"
            target.write_text("before\n")
            command = [sys.executable, "-c", "pass"]
            session = self.init(cwd, {
                "mode": "implement", "objective": "verify external edit",
                "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
                "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
            })
            result = test_runtime.run_script("validator_runner.py", None, "--session-dir", str(session),
                                             "--validator-id", "unit", "--criterion-id", "AC1",
                                             "--", *command, cwd=cwd)
            self.assertEqual(result.returncode, 0, result.stderr)
            target.write_text("after\n")
            output = test_runtime.run_script("resume_session.py", None, "--session-dir", str(session), cwd=cwd)
            self.assertEqual(output.returncode, 0, output.stderr)
            resumed = json.loads(output.stdout)
            self.assertEqual(resumed["completed_criteria"], [])
            self.assertEqual(resumed["pending_criteria"], ["AC1"])

    def test_opencode_recovery_cannot_assume_completion_log_is_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Path(tmp) / "opencode-abc"
            session.mkdir()
            (session / "contract.json").write_text(json.dumps({
                "acceptance_criteria": [{"id": "AC1", "statement": "pass"}],
            }))
            (session / "evidence.jsonl").write_text("")
            (session / "coverage.json").write_text(json.dumps({"AC1": "PASS"}))
            summary = summarize_session(session)
            self.assertFalse(summary["evidence_integrity"]["valid"])
            self.assertIn("OpenCode", summary["evidence_integrity"]["reason"])
            self.assertEqual(summary["acceptance_criteria"]["AC1"]["status"], "PENDING")

    def test_summarize_cli(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cwd = Path(temp.name)
        session = self.init(cwd, {"mode": "implement", "objective": "cli-check"})
        result = subprocess.run(
            [sys.executable, str(ROOT / "gravitas_cli.py"), "summarize",
             "--session-dir", str(session)],
            text=True, capture_output=True, cwd=cwd, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["objective"], "cli-check")

    def test_context_cli(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        result = subprocess.run(
            [sys.executable, str(ROOT / "gravitas_cli.py"), "context",
             "--root", str(root), "--changed", "module.py", "--depth", "dependency"],
            text=True, capture_output=True, cwd=root, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        context = json.loads(result.stdout)
        self.assertIn("consumer.py", context["files"])
        self.assertIn("imports-target", context["reasons"]["consumer.py"])

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_budgeted_context_preserves_mandatory_data_and_reports_limits(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        (root / "consumer.py").write_text(CONSUMER + "# context\n" * 5000)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "."], cwd=root, check=True)
        subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                        "commit", "-qm", "baseline"], cwd=root, check=True)
        session = self.init(root, {
            "mode": "implement", "objective": "do not drop this requirement",
            "acceptance_criteria": [{"id": "AC1", "statement": "keep this constraint"}],
        })
        write_lf(root / "module.py", MODULE + "# changed\n")
        (session / "failures.jsonl").write_text(json.dumps({"error": "important failure " * 100}) + "\n")
        full = compile_context(root, session, ["module.py", "module.py"], "dependency", 100000, 500)
        self.assertEqual(full["status"], "ok")
        self.assertEqual(full["budget"]["estimated_input_tokens"], estimate_tokens(full))
        self.assertEqual(full["budget"]["output_tokens"], 500)
        self.assertEqual([f["path"] for f in full["files"]].count("module.py"), 1)
        self.assertTrue(any(f["path"] == "consumer.py" and "imports-target" in f["reasons"] for f in full["files"]))
        self.assertTrue(any(f["path"] == "pyproject.toml" and "configures-target" in f["reasons"] for f in full["files"]))
        self.assertEqual(full["mandatory"]["contract"]["acceptance_criteria"][0]["statement"], "keep this constraint")
        self.assertIn("important failure " * 100, full["mandatory"]["failures.jsonl"])
        self.assertEqual(full["mandatory"]["evidence.jsonl"], "")
        self.assertIn("# changed", full["mandatory"]["git_diff"]["text"])
        self.assertEqual(full["files"][0]["sha256"], hashlib.sha256((root / "module.py").read_bytes()).hexdigest())
        sources = full["provenance"]["sources"]

        def source_record(kind, path):
            matches = [item for item in sources if item["kind"] == kind and item["path"] == path]
            self.assertEqual(len(matches), 1)
            return matches[0]

        session_path = session.relative_to(root).as_posix()
        for kind, name in (("contract", "contract.json"), ("recovery", "state.json"),
                           ("recovery", "failures.jsonl"), ("recovery", "evidence.jsonl")):
            raw = (session / name).read_bytes()
            recorded = source_record(kind, f"{session_path}/{name}")
            self.assertEqual(recorded["sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(recorded["byte_length"], len(raw))
        diff_bytes = subprocess.run(
            ["git", "diff", "--no-ext-diff", "--no-textconv", "--no-color", "HEAD", "--"],
            cwd=root, capture_output=True, check=True).stdout
        self.assertEqual(source_record("git_diff", "git diff HEAD")["sha256"],
                         hashlib.sha256(diff_bytes).hexdigest())
        index_bytes = json.dumps(gravitas_repo.get_index(root, refresh=False), sort_keys=True,
                                 separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        index_record = source_record("retrieval_index", ".gravitas/repo-index.json")
        self.assertEqual(index_record["sha256"], hashlib.sha256(index_bytes).hexdigest())
        self.assertEqual(full["retrieval"]["index_sha256"], index_record["sha256"])
        module_record = source_record("retrieved_file", "module.py")
        self.assertEqual(module_record["sha256"], hashlib.sha256((root / "module.py").read_bytes()).hexdigest())
        summary_bytes = json.dumps(full["mandatory"]["summary"], sort_keys=True,
                                   separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        summary_record = source_record("derived", "session summary")
        self.assertEqual(summary_record["sha256"], hashlib.sha256(summary_bytes).hexdigest())
        self.assertEqual(sources, sorted(sources, key=lambda item: (item["kind"], item["path"])))
        self.assertEqual(len([item for item in sources
                              if item["kind"] == "retrieved_file" and item["path"] == "module.py"]), 1)
        self.assertEqual(full, compile_context(root, session, ["module.py", "module.py"], "dependency", 100000, 500))
        with patch.object(gravitas_repo, "MAX_FILES", 2):
            incomplete_index = compile_context(root, session, ["module.py"], "dependency", 100000, 500)
        self.assertIn({"reason": "source-file-limit"}, incomplete_index["retrieval"]["index_limitations"])
        self.assertIn({"reason": "source-file-limit"},
                      incomplete_index["provenance"]["truncations"]["index_limitations"])
        limited_index = next(item for item in incomplete_index["provenance"]["sources"]
                             if item["kind"] == "retrieval_index")
        self.assertEqual(incomplete_index["retrieval"]["index_sha256"], limited_index["sha256"])
        cli = subprocess.run([
            sys.executable, str(ROOT / "gravitas_cli.py"), "context", "--root", str(root),
            "--changed", "module.py", "--session-dir", str(session), "--input-budget", "100000",
            "--output-budget", "500",
        ], text=True, capture_output=True, cwd=root, check=False)
        self.assertEqual(cli.returncode, 0, cli.stderr + cli.stdout)
        self.assertEqual(json.loads(cli.stdout)["budget"]["output_tokens"], 500)
        minimal = compile_context(root, session, ["module.py"], "target", 100000, 500)
        limited = compile_context(root, session, ["module.py"], "dependency",
                                  minimal["budget"]["estimated_input_tokens"] + 800, 500)
        self.assertEqual(limited["status"], "ok")
        self.assertTrue(any(item["path"] == "consumer.py" and item["reason"] == "input budget"
                            for item in limited["omitted"]))
        limited_consumer = next(item for item in limited["provenance"]["sources"]
                                if item["kind"] == "retrieved_file" and item["path"] == "consumer.py")
        self.assertEqual(limited_consumer["status"], "omitted")
        self.assertEqual(limited_consumer["reason"], "input budget")
        self.assertLessEqual(limited["budget"]["estimated_input_tokens"], limited["budget"]["input_tokens"])
        constrained = compile_context(root, session, ["module.py"], "dependency", 10, 500)
        self.assertEqual(constrained["status"], "budget_conflict")
        self.assertEqual(constrained["files"][0]["content"], MODULE + "# changed\n")
        self.assertTrue(constrained["omitted"])
        self.assertEqual(next(item for item in constrained["provenance"]["sources"]
                              if item["kind"] == "retrieved_file" and item["path"] == "module.py")["status"],
                         "included")
        self.assertGreater(constrained["budget"]["estimated_input_tokens"], 10)
        missing = compile_context(root, session, ["missing.py"], "target", 100000, 500)
        self.assertEqual(missing["status"], "incomplete")
        self.assertEqual(missing["missing_targets"], ["missing.py"])
        (root / "module.py").write_text("x" * 4_000_100 + "\n")
        oversized = compile_context(root, session, ["module.py"], "target", 100000, 500)
        self.assertEqual(oversized["status"], "incomplete")
        self.assertFalse(oversized["mandatory"]["git_diff"]["available"])
        oversized_diff = next(item for item in oversized["provenance"]["sources"]
                              if item["kind"] == "git_diff")
        self.assertEqual(oversized_diff["status"], "unavailable")
        self.assertIsNone(oversized_diff["sha256"])
        oversized_source = next(item for item in oversized["provenance"]["sources"]
                                if item["kind"] == "retrieved_file" and item["path"] == "module.py")
        self.assertEqual(oversized_source["status"], "unavailable")
        self.assertIsNone(oversized_source["sha256"])
        self.assertTrue(any("one megabyte" in item for item in oversized["missing_targets"]))

    def test_budgeted_context_reports_missing_git_and_rejects_session_escape(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        session = self.init(root, {"mode": "implement", "objective": "x"})
        result = compile_context(root, session, ["module.py"], "target", 100000, 500)
        self.assertEqual(result["status"], "incomplete")
        self.assertIn("git diff against HEAD unavailable", result["missing_mandatory"])
        with self.assertRaises(ValueError):
            compile_context(root, session, ["module.py"], "target", 100000, 0)
        (session / "failures.jsonl").write_text("x" * 4_000_001)
        oversized = compile_context(root, session, ["module.py"], "target", 100000, 500)
        self.assertIsNone(oversized["mandatory"]["failures.jsonl"])
        self.assertTrue(any("failures.jsonl unavailable" in item and "exceeds" in item
                            for item in oversized["missing_mandatory"]))
        (session / "failures.jsonl").write_text("")
        with tempfile.TemporaryDirectory() as outside:
            outside_security = Path(outside) / "security.md"
            outside_security.write_text("external content")
            try:
                (root / "SECURITY.md").symlink_to(outside_security)
            except OSError as error:
                self.skipTest(f"symlinks unavailable: {error}")
            unsafe = compile_context(root, session, ["module.py"], "target", 100000, 500)
            self.assertTrue(any("SECURITY.md" in item and "outside workspace" in item
                                for item in unsafe["missing_mandatory"]))
            self.assertNotIn("external content", json.dumps(unsafe))
            state = session / "state.json"
            state.unlink()
            try:
                state.symlink_to(Path(outside) / "state.json")
            except OSError as error:
                self.skipTest(f"symlinks unavailable: {error}")
            with self.assertRaisesRegex(ValueError, "escapes"):
                compile_context(root, session, ["module.py"], "target", 100000, 500)

    def test_budgeted_context_degrades_gracefully_on_corrupt_or_non_object_state(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        session = self.init(root, {"mode": "implement", "objective": "recover gracefully"})
        session_path = session.relative_to(root).as_posix()
        for raw, expected_fragment in (
            ("{corrupt", "Expecting property name"),
            ("[]", "session state must be an object"),
        ):
            with self.subTest(raw=raw):
                (session / "state.json").write_text(raw, encoding="utf-8")
                result = compile_context(root, session, ["module.py"], "target", 100000, 500)
                self.assertEqual(result["status"], "incomplete")
                self.assertIsNone(result["mandatory"]["state.json"])
                self.assertTrue(any(
                    "state.json unavailable" in item and expected_fragment in item
                    for item in result["missing_mandatory"]
                ))
                state_records = [
                    item for item in result["provenance"]["sources"]
                    if item["kind"] == "recovery" and item["path"] == f"{session_path}/state.json"
                ]
                self.assertEqual(len(state_records), 1)
                self.assertEqual(state_records[0]["status"], "unavailable")
                self.assertIsNone(state_records[0]["sha256"])
                self.assertIn(expected_fragment, state_records[0]["reason"])

    def test_budgeted_context_records_retrieval_truncation(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        session = self.init(root, {"mode": "implement", "objective": "record truncation"})
        ranked = {"depth": "dependency", "files": ["module.py"],
                  "omitted_files": ["hidden.py", "pyproject.toml"], "reasons": {}}
        with patch.object(gravitas_repo, "context_for", return_value=ranked):
            result = compile_context(root, session, ["module.py"], "dependency", 100000, 500)
        self.assertEqual(result["provenance"]["truncations"]["retrieval_paths"],
                         ["hidden.py", "pyproject.toml"])
        self.assertEqual(result["provenance"]["truncations"]["selected_via_config"], ["pyproject.toml"])
        self.assertIn({"path": "hidden.py", "reason": "retrieval file limit"}, result["omitted"])
        self.assertFalse(any(item["path"] == "pyproject.toml" for item in result["omitted"]))
        hidden = next(item for item in result["provenance"]["sources"]
                      if item["kind"] == "retrieved_file" and item["path"] == "hidden.py")
        self.assertEqual(hidden["status"], "omitted")
        self.assertIsNone(hidden["sha256"])
        config = next(item for item in result["provenance"]["sources"]
                      if item["kind"] == "retrieved_file" and item["path"] == "pyproject.toml")
        self.assertEqual(config["status"], "included")

    def test_budgeted_context_cli_returns_failure_on_mandatory_overflow(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        session = self.init(root, {"mode": "implement", "objective": "must remain"})
        result = subprocess.run([
            sys.executable, str(ROOT / "gravitas_cli.py"), "context", "--root", str(root),
            "--changed", "module.py", "--session-dir", str(session), "--input-budget", "10",
        ], text=True, capture_output=True, cwd=root, check=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        context = json.loads(result.stdout)
        self.assertEqual(context["status"], "budget_conflict")
        self.assertEqual(context["mandatory"]["contract"]["objective"], "must remain")

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_budgeted_context_preserves_scoped_and_explicit_instructions(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        (root / "src").mkdir()
        write_lf(root / "src" / "module.py", "value = 1\n")
        write_lf(root / "AGENTS.md", "root rule\n")
        write_lf(root / "SECURITY.md", "security rule\n")
        write_lf(root / "src" / "AGENTS.md", "local rule\n")
        (root / "other").mkdir()
        write_lf(root / "other" / "AGENTS.md", "unrelated rule\n")
        write_lf(root / "skill.md", "task procedure\n")
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "."], cwd=root, check=True)
        subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                        "commit", "-qm", "baseline"], cwd=root, check=True)
        session = self.init(root, {"mode": "implement", "objective": "x"})
        result = compile_context(root, session, ["src/module.py"], "target", 100000, 500,
                                 instruction_paths=["skill.md", "skill.md"])
        self.assertEqual(result["status"], "ok")
        instructions = result["mandatory"]["instructions"]
        self.assertEqual({entry["path"] for entry in instructions},
                         {"AGENTS.md", "SECURITY.md", "src/AGENTS.md", "skill.md"})
        self.assertEqual(next(item for item in instructions if item["path"] == "src/AGENTS.md")["content"], "local rule\n")
        self.assertEqual(next(item for item in instructions if item["path"] == "skill.md")["sha256"],
                         hashlib.sha256(b"task procedure\n").hexdigest())
        skill_record = next(item for item in result["provenance"]["sources"]
                            if item["kind"] == "instruction" and item["path"] == "skill.md")
        self.assertEqual(skill_record["sha256"], hashlib.sha256(b"task procedure\n").hexdigest())
        limited = compile_context(root, session, ["src/module.py"], "target", 10, 500,
                                  instruction_paths=["skill.md"])
        self.assertEqual(limited["status"], "budget_conflict")
        self.assertEqual(len(limited["mandatory"]["instructions"]), 4)
        missing = compile_context(root, session, ["src/module.py"], "target", 100000, 500,
                                  instruction_paths=["absent.md", "../escape.md"])
        self.assertEqual(missing["status"], "incomplete")
        self.assertTrue(any("absent.md" in item for item in missing["missing_mandatory"]))
        self.assertTrue(any("outside workspace" in item for item in missing["missing_mandatory"]))
        missing_skill = next(item for item in missing["provenance"]["sources"]
                             if item["kind"] == "instruction" and item["path"] == "absent.md")
        self.assertEqual(missing_skill["status"], "unavailable")
        instruction_target = compile_context(root, session, ["AGENTS.md"], "target", 100000, 500)
        self.assertEqual(instruction_target["files"][0]["content_ref"], "AGENTS.md")
        self.assertNotIn("content", instruction_target["files"][0])
        cli = subprocess.run([
            sys.executable, str(ROOT / "gravitas_cli.py"), "context", "--root", str(root),
            "--changed", "src/module.py", "--session-dir", str(session), "--input-budget", "100000",
            "--instruction", "skill.md",
        ], text=True, capture_output=True, cwd=root, check=False)
        self.assertEqual(cli.returncode, 0, cli.stderr + cli.stdout)
        self.assertIn("skill.md", [item["path"] for item in json.loads(cli.stdout)["mandatory"]["instructions"]])


class ProgressiveDisclosureTests(unittest.TestCase):
    def _init_session(self, cwd, contract):
        result = test_runtime.run_script(
            "init_session.py", None, "--task-id", "t81",
            "--contract-json", json.dumps(contract), cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        return cwd / ".gravitas/sessions/t81"

    def test_disclose_output_chunks_and_continuation_tokens(self):
        text = "\n".join(f"line {i}" for i in range(1, 12))
        c1 = disclose_output(text, chunk=1, chunk_lines=5)
        self.assertEqual(c1["chunk"], 1)
        self.assertEqual(c1["total_chunks"], 3)
        self.assertEqual(c1["kept_lines"], 5)
        self.assertEqual(c1["remaining_lines"], 6)
        self.assertTrue(c1["has_more"])
        self.assertEqual(c1["next_chunk"], 2)
        self.assertTrue(c1["continuation_token"].startswith("chunk:2:"))
        self.assertIn("... (6 more lines, ask for chunk 2)", c1["text"])

        c3 = disclose_output(text, chunk=3, chunk_lines=5)
        self.assertFalse(c3["has_more"])
        self.assertIsNone(c3["next_chunk"])
        self.assertIsNone(c3["continuation_token"])
        self.assertEqual(c3["kept_lines"], 1)

        with self.assertRaises(ValueError):
            disclose_output(text, chunk=4, chunk_lines=5)

    def test_disclose_file_symbol_and_line_range_and_boundary(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        write_lf(
            root / "long_mod.py",
            "def first():\n    return 1\n\ndef target_fn(x):\n"
            + "\n".join(f"    v{i} = {i}" for i in range(10))
            + "\n    return x\n",
        )
        sym = disclose_file(root, "long_mod.py", symbol="target_fn", chunk=1, chunk_lines=4)
        self.assertEqual(sym["symbol"], "target_fn")
        self.assertEqual(sym["start_line"], 4)
        self.assertTrue(sym["has_more"])
        self.assertIn("def target_fn(x):", sym["text"])

        rng = disclose_file(root, "long_mod.py", start_line=1, end_line=2)
        self.assertFalse(rng["has_more"])
        self.assertEqual(rng["text"], "def first():\n    return 1")

        with self.assertRaises(ValueError):
            disclose_file(root, "../outside.py")

    def test_compile_context_disclosure_flag_leaves_default_unchanged(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "src").mkdir()
        write_lf(root / "src/module.py", "def connect():\n    return 1\n")
        write_lf(
            root / "src/consumer.py",
            "from src.module import connect\n" + "\n".join(f"x{i} = connect()" for i in range(60)) + "\n",
        )
        session = root / ".gravitas/sessions/s1"
        session.mkdir(parents=True)
        write_lf(session / "contract.json", json.dumps({
            "task_id": "T-81",
            "mode": "implement",
            "objective": "Disclose long related files progressively",
            "allowed_scope": ["src/**"],
            "acceptance_criteria": [{"id": "C1", "description": "Passes"}],
        }))
        write_lf(session / "state.json", json.dumps({"phase": "implement", "next_action": "run tests"}))
        write_lf(session / "failures.jsonl", "")
        write_lf(session / "evidence.jsonl", "")

        default_res = compile_context(root, session, ["src/module.py"], "dependency", 100000, 500)
        self.assertNotIn("task_reminder", default_res)
        consumer_default = next(f for f in default_res["files"] if f["path"] == "src/consumer.py")
        self.assertNotIn("disclosure", consumer_default)

        disclosed_res = compile_context(
            root, session, ["src/module.py"], "dependency", 100000, 500,
            disclosure=True, disclosure_lines=5,
        )
        self.assertIn("task_reminder", disclosed_res)
        self.assertEqual(disclosed_res["task_reminder"]["objective"], "Disclose long related files progressively")
        consumer_disc = next(f for f in disclosed_res["files"] if f["path"] == "src/consumer.py")
        self.assertTrue(consumer_disc["disclosure"]["has_more"])
        self.assertEqual(consumer_disc["disclosure"]["next_chunk"], 2)
        self.assertIn("ask for chunk 2", consumer_disc["content"])

        reminder = task_state_reminder(session)
        self.assertEqual(reminder["phase"], "implement")
        self.assertEqual(reminder["next_action"], "run tests")

        contract = json.loads((session / "contract.json").read_text())
        contract["objective"] = "long objective " * 2000
        write_lf(session / "contract.json", json.dumps(contract))
        baseline = compile_context(root, session, ["src/module.py"], "target", 100000, 500)
        tight_budget = baseline["budget"]["estimated_input_tokens"] + 100
        constrained = compile_context(root, session, ["src/module.py"], "target",
                                      tight_budget, 500, disclosure=True)
        self.assertEqual(constrained["status"], "budget_conflict")
        self.assertGreater(constrained["budget"]["estimated_input_tokens"], tight_budget)
        self.assertEqual(constrained["task_reminder"]["objective"], contract["objective"])

    def test_compile_context_symptom_scout_window_and_bucket_budget_and_drop_order(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        write_lf(root / "module.py", "def connect():\n    return 1\n")
        filler = "\n".join(f"pad_{i} = {i}" for i in range(60))
        write_lf(
            root / "consumer.py",
            f"from module import connect\n{filler}\n\ndef settle_invoice():\n    return connect()\n",
        )
        write_lf(root / "z_same_dir_extra.py", "EXTRA = " + ("'x' * 50\n" * 40))
        session = self._init_session(root, {
            "mode": "implement",
            "objective": "keep contract objective",
            "acceptance_criteria": [{"id": "AC-1", "statement": "fix settle_invoice"}],
            "allowed_write_scope": ["module.py"],
        })
        (session / "failures.jsonl").write_text(
            "\n".join(json.dumps({"error": f"failure line {i} " + ("x" * 80)}) for i in range(40)) + "\n"
        )
        (session / "evidence.jsonl").write_text(
            "\n".join(json.dumps({"note": f"evidence line {i} " + ("y" * 80)}) for i in range(40)) + "\n"
        )

        fixed_split = {"retrieval": 3000, "evidence": 500, "history": 500}
        scoped = compile_context(
            root, session, ["module.py"], "dependency", 4000, 500,
            disclosure=True, disclosure_lines=6, symptom="settle_invoice",
            budget_split=fixed_split,
        )
        self.assertIn("split", scoped["budget"])
        self.assertTrue(scoped["budget"]["split"]["evidence_elided"])
        self.assertTrue(scoped["budget"]["split"]["history_elided"])
        consumer_entry = next(item for item in scoped["files"] if item["path"] == "consumer.py")
        self.assertEqual(consumer_entry["disclosure"]["mode"], "scout_window")
        self.assertIn("settle_invoice", consumer_entry["content"])
        self.assertGreater(consumer_entry["disclosure"]["start_line"], 1)

        # Tight budget must drop lowest-reason file (z_same_dir_extra.py) before higher-reason consumer.py
        baseline_tokens = scoped["budget"]["estimated_input_tokens"]
        tight_budget = baseline_tokens - 60
        tight = compile_context(
            root, session, ["module.py"], "dependency",
            tight_budget, 500,
            disclosure=True, disclosure_lines=6, symptom="settle_invoice",
            budget_split={"retrieval": tight_budget - 1000, "evidence": 500, "history": 500},
        )
        included_paths = {item["path"] for item in tight["files"]}
        omitted_paths = {item["path"] for item in tight["omitted"]}
        self.assertIn("consumer.py", included_paths)
        self.assertIn("z_same_dir_extra.py", omitted_paths)

    def test_summarize_budget_and_disclose_cli(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        write_lf(
            root / "long_mod.py",
            "def first():\n    return 1\n\ndef target_fn(x):\n"
            + "\n".join(f"    v{i} = {i}" for i in range(12))
            + "\n    return x\n",
        )
        session = self._init_session(root, {
            "mode": "implement",
            "objective": "retain core objective",
            "acceptance_criteria": [{"id": "AC-1", "statement": "pass"}],
            "allowed_write_scope": ["long_mod.py"],
        })
        (session / "state.json").write_text(json.dumps({
            "phase": "verify",
            "read_files": [f"file_{i}.py" for i in range(40)],
            "findings": [f"finding_{i} " + ("z" * 40) for i in range(20)],
            "next_action": "run tests",
        }))

        full_summary = summarize_session(session)
        trimmed = summarize_session(session, max_tokens=max(120, estimate_tokens(full_summary) // 2))
        self.assertEqual(trimmed["budget"]["estimated_tokens"], estimate_tokens(trimmed))
        self.assertLessEqual(estimate_tokens(trimmed), trimmed["budget"]["max_tokens"])
        tiny = summarize_session(session, max_tokens=1)
        self.assertEqual(tiny["budget"]["estimated_tokens"], estimate_tokens(tiny))
        self.assertEqual(trimmed["objective"], "retain core objective")
        self.assertEqual(trimmed["next_action"], "run tests")
        self.assertEqual(trimmed["budget"]["status"], "trimmed")
        self.assertIn("files_inspected", trimmed["budget"]["omitted_fields"])

        conflict = subprocess.run([
            sys.executable, str(ROOT / "gravitas_cli.py"), "summarize",
            "--session-dir", str(session), "--max-tokens", "5",
        ], text=True, capture_output=True, cwd=root, check=False)
        self.assertEqual(conflict.returncode, 1)
        self.assertEqual(json.loads(conflict.stdout)["budget"]["status"], "budget_conflict")

        sym_cli = subprocess.run([
            sys.executable, str(ROOT / "gravitas_cli.py"), "disclose",
            "--root", str(root), "--path", "long_mod.py", "--symbol", "target_fn",
            "--chunk", "1", "--chunk-lines", "4",
        ], text=True, capture_output=True, cwd=root, check=False)
        self.assertEqual(sym_cli.returncode, 0, sym_cli.stderr)
        sym_data = json.loads(sym_cli.stdout)
        self.assertEqual(sym_data["symbol"], "target_fn")
        self.assertTrue(sym_data["has_more"])
        self.assertIn("ask for chunk 2", sym_data["text"])

        esc_cli = subprocess.run([
            sys.executable, str(ROOT / "gravitas_cli.py"), "disclose",
            "--root", str(root), "--path", "../outside.py",
        ], text=True, capture_output=True, cwd=root, check=False)
        self.assertEqual(esc_cli.returncode, 1)
        self.assertIn("error", json.loads(esc_cli.stdout))

    def test_continuation_token_round_trip_and_post_overhead_budget_split(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        write_lf(root / "module.py", "def connect():\n    return 1\n")
        filler = "\n".join(f"pad_{i} = {i}" for i in range(45))
        write_lf(
            root / "consumer.py",
            f"from module import connect\n{filler}\n\ndef settle_invoice():\n    return connect()\n\n"
            + "\n".join(f"tail_{i} = {i}" for i in range(15))
            + "\n",
        )
        session = self._init_session(root, {
            "mode": "implement",
            "objective": "verify token resume and post-overhead split",
            "acceptance_criteria": [{"id": "AC-1", "statement": "pass"}],
            "allowed_write_scope": ["module.py"],
        })

        compiled = compile_context(
            root, session, ["module.py"], "dependency", 6000, 500,
            disclosure=True, disclosure_lines=6, symptom="settle_invoice",
        )
        allocated = compiled["budget"]["split"]["allocated"]
        # Split reflects post-contract/provenance remaining headroom, not raw input_budget.
        self.assertLess(sum(allocated.values()), 6000)

        consumer_entry = next(item for item in compiled["files"] if item["path"] == "consumer.py")
        token = consumer_entry["disclosure"]["continuation_token"]
        self.assertTrue(token.startswith("lines:"))

        resumed_cli = subprocess.run([
            sys.executable, str(ROOT / "gravitas_cli.py"), "disclose",
            "--root", str(root), "--path", "consumer.py",
            "--continuation-token", token, "--chunk-lines", "8",
        ], text=True, capture_output=True, cwd=root, check=False)
        self.assertEqual(resumed_cli.returncode, 0, resumed_cli.stderr)
        resumed = json.loads(resumed_cli.stdout)
        self.assertEqual(resumed["start_line"], consumer_entry["disclosure"]["end_line"] + 1)
        self.assertIn("tail_1 = 1", resumed["text"])

        for selection in ({"start_line": 2, "end_line": 8}, {"symbol": "settle_invoice"}):
            first = disclose_file(root, "consumer.py", chunk_lines=1, **selection)
            expected = (root / "consumer.py").read_text().splitlines()[first["start_line"] - 1:first["end_line"]]
            seen = [first["text"].splitlines()[0]]
            page = first
            while page["has_more"]:
                page = disclose_file(root, "consumer.py", continuation_token=page["continuation_token"], chunk_lines=2)
                seen.extend(page["text"].splitlines()[:page["kept_lines"]])
            self.assertEqual(seen, expected)

        # Chunk continuation token also resumes and rejects stale file edits.
        c1 = disclose_file(root, "consumer.py", chunk=1, chunk_lines=10)
        c2 = disclose_file(root, "consumer.py", continuation_token=c1["continuation_token"], chunk_lines=10)
        self.assertEqual(c2["chunk"], 2)
        write_lf(root / "consumer.py", "# changed\n")
        with self.assertRaisesRegex(ValueError, "does not match current file content"):
            disclose_file(root, "consumer.py", continuation_token=c1["continuation_token"], chunk_lines=10)

    def test_iter_source_files_prunes_skipped_dirs_and_respects_symbol_boundaries(self):
        temp, root = make_repo()
        self.addCleanup(temp.cleanup)
        root = root.resolve()
        (root / "node_modules" / "pkg").mkdir(parents=True)
        write_lf(root / "node_modules" / "pkg" / "ignored.py", "def connect():\n    return 0\n")
        (root / ".git" / "objects").mkdir(parents=True)
        write_lf(root / ".git" / "objects" / "ignored.py", "def connect():\n    return 0\n")
        write_lf(root / "partial_name.py", "def connect_v2():\n    return 1\n")
        (root / "pkg").mkdir()
        write_lf(root / "pkg" / "pyproject.toml", "[project]\nname = 'pkg'\n")
        write_lf(root / "pkg" / "a.py", "def helper():\n    return 1\n")
        write_lf(root / "pkg" / "b.py", "def other_helper():\n    return 2\n")

        seen_walks = []
        original_walk = gravitas_repo.os.walk

        def recording_walk(top, *args, **kwargs):
            for dirpath, dirnames, filenames in original_walk(top, *args, **kwargs):
                seen_walks.append(Path(dirpath).name)
                yield dirpath, dirnames, filenames

        with patch.object(gravitas_repo.os, "walk", side_effect=recording_walk):
            files = list(gravitas_repo.iter_source_files(root))

        relatives = [p.relative_to(root).as_posix() for p in files]
        self.assertNotIn("node_modules/pkg/ignored.py", relatives)
        self.assertNotIn(".git/objects/ignored.py", relatives)
        self.assertNotIn("node_modules", seen_walks)
        self.assertNotIn(".git", seen_walks)
        self.assertNotIn("objects", seen_walks)

        index = get_index(root, refresh=False)
        self.assertNotIn("partial_name.py", index["files"]["module.py"]["callers"])
        self.assertEqual(
            index["files"]["pkg/a.py"]["configured_by"],
            ["pkg/pyproject.toml", "pyproject.toml"],
        )
        self.assertEqual(
            index["files"]["pkg/b.py"]["configured_by"],
            ["pkg/pyproject.toml", "pyproject.toml"],
        )

    def test_shared_active_failures_rearms_ban_after_new_failure(self):
        import evidence_chain

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        session = Path(temp.name)
        resolution = {
            "fingerprint": "fp-1",
            "resolution_id": "res-1",
            "reason": "updated target",
            "timestamp": "2026-12-14T00:00:00+00:00",
            "required_reads": ["*"],
            "criterion_ids": [],
        }
        failures_path = session / "failures.jsonl"
        failures_path.write_text(
            "\n".join([
                json.dumps({"fingerprint": "fp-1", "tool": "edit_file"}),
                json.dumps({**resolution, "resolved": True}),
                json.dumps({"fingerprint": "fp-1", "tool": "edit_file"}),
                "not-json",
            ]) + "\n",
            encoding="utf-8",
        )
        loaded = evidence_chain.load_failures(session)
        self.assertEqual(len(loaded), 3)
        active = evidence_chain.active_failures(loaded, {"res-1": resolution})
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["fingerprint"], "fp-1")
        self.assertNotIn("resolved", active[0])


if __name__ == "__main__":
    unittest.main()
