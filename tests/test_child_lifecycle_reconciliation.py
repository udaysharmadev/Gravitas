"""Regression tests for child-session lifecycle reconciliation and Stop-hook deadlock fixes.

Covers all 14 lifecycle scenarios:
1.  Normal child completion.
2.  Child completion with evidence.
3.  Read-only child completion (including repeated Stop hook calls).
4.  Explicit child cancellation.
5.  Forced child termination (manage_subagents kill / kill_all, failed kill, list).
6.  Parent termination with active children.
7.  Repeated kill operations.
8.  Repeated handoff operations (including tampered evidence check).
9.  Child process crash.
10. Parent process crash (interrupted handoff + truncated state.json).
11. Missing child evidence.
12. Orphaned persisted child record.
13. Stop hook after all children are completed.
14. Stop hook with a genuinely incomplete child.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import child_session
import evidence_chain
from session_context import conversation_key


def _isolated_env(workspace: Path) -> dict[str, str]:
    env = os.environ.copy()
    home = str(workspace / ".test-home")
    env["HOME"] = home
    if os.name == "nt":
        env["USERPROFILE"] = home
    return env


def _run_hook(script: str, payload: dict | None, *, cwd: Path, args: tuple[str, ...] = ()) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        input=json.dumps(payload) if payload is not None else None,
        text=True,
        capture_output=True,
        cwd=cwd,
        env=_isolated_env(cwd),
        timeout=20.0,
        check=False,
    )


def _run_cli(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "gravitas_cli.py"), *args],
        text=True,
        capture_output=True,
        cwd=cwd,
        env=_isolated_env(cwd),
        timeout=20.0,
        check=False,
    )


def _formal_contract(workspace: Path) -> dict:
    return {
        "mode": "implement",
        "objective": "Child lifecycle reconciliation test",
        "allowed_write_scope": [str(workspace.resolve())],
        "acceptance_criteria": [
            {"id": "AC1", "statement": "Parent AC1", "validators": ["unit"]},
        ],
        "validators": [
            {"id": "unit", "command": [sys.executable, "-c", "pass"], "criterion_ids": ["AC1"]},
        ],
        "required_validators": ["unit"],
        "budget": "balanced",
    }


def _init_parent(workspace: Path, conv_id: str) -> tuple[Path, dict]:
    res = _run_hook(
        "init_session.py",
        None,
        cwd=workspace,
        args=("--conversation-id", conv_id, "--contract-json", json.dumps(_formal_contract(workspace))),
    )
    if res.returncode != 0:
        raise AssertionError(f"init_session failed: {res.stderr or res.stdout}")
    return workspace / json.loads(res.stdout)["session_dir"], {"conversationId": conv_id, "workspacePaths": [str(workspace)]}


def _spawn_and_claim(
    workspace: Path,
    parent_payload: dict,
    child_conv_id: str,
    *,
    role: str = "coder",
    read_only: bool = False,
    prompt: str = "Do delegated work",
) -> tuple[Path, dict, str]:
    spec: dict[str, object] = {"Role": role, "Prompt": prompt}
    if read_only:
        spec["ReadOnly"] = True
    spawn = _run_hook(
        "pre_tool.py",
        {**parent_payload, "toolCall": {"name": "invoke_subagent", "args": {"Subagents": [spec]}}},
        cwd=workspace,
    )
    if spawn.returncode != 0:
        raise AssertionError(f"pre_tool spawn failed: {spawn.stderr}")
    decision = json.loads(spawn.stdout)
    if decision.get("decision") != "allow":
        raise AssertionError(f"spawn denied: {decision}")
    child_prompt = decision["overwrite"]["Subagents"][0]["Prompt"]
    child_payload = {
        "conversationId": child_conv_id,
        "workspacePaths": [str(workspace)],
        "lastUserInput": child_prompt,
    }
    start = _run_hook("session_start.py", child_payload, cwd=workspace)
    if start.returncode != 0:
        raise AssertionError(f"child session_start failed: {start.stderr}")
    child_key = conversation_key(child_payload)
    assert child_key is not None
    child_dir = workspace / ".gravitas" / "sessions" / child_key
    return child_dir, child_payload, child_key


def _pass_validator(workspace: Path, session_dir: Path, criterion: str = "AC1") -> None:
    res = _run_hook(
        "validator_runner.py",
        None,
        cwd=workspace,
        args=("--session-dir", str(session_dir), "--validator-id", "unit", "--criterion-id", criterion,
              "--", sys.executable, "-c", "pass"),
    )
    if res.returncode != 0:
        raise AssertionError(f"validator_runner failed: {res.stderr or res.stdout}")


class ChildLifecycleReconciliationTests(unittest.TestCase):
    def test_managed_jobs_block_stop_even_when_state_mirror_is_missing(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            session_dir, payload = _init_parent(ws, "job-pending")
            _pass_validator(ws, session_dir)
            job = session_dir / "jobs" / "job-pending"
            job.mkdir(parents=True)
            meta = {"job_id": job.name, "job_key": "pending", "status": "running", "pid": os.getpid()}
            for content in (json.dumps(meta), "{"):
                (job / "meta.json").write_text(content, encoding="utf-8")
                result = _run_hook("stop_gate.py", {**payload, "fullyIdle": True}, cwd=ws)
                decision = json.loads(result.stdout)
                self.assertEqual(decision["decision"], "continue", decision)
                self.assertIn("job", decision["reason"])

    def _isolate_anchors(self, workspace: Path) -> None:
        anchor_root = workspace / ".test-home" / ".gravitas" / "anchors"
        p = patch.object(
            evidence_chain,
            "anchor_path",
            side_effect=lambda session: anchor_root / f"{evidence_chain._session_key(session)}.jsonl",
        )
        p.start()
        self.addCleanup(p.stop)

    # Scenario 1 & 13: Normal child completion + Stop hook after all children complete.
    def test_01_13_normal_child_completion_and_parent_stop_allow(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            parent_dir, parent_payload = _init_parent(ws, "p-norm")
            child_dir, child_payload, child_key = _spawn_and_claim(ws, parent_payload, "c-norm", prompt="Implement AC1")
            _pass_validator(ws, child_dir, "AC1")
            _pass_validator(ws, parent_dir, "AC1")

            child_stop = json.loads(_run_hook("stop_gate.py", {**child_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(child_stop["decision"], "allow", child_stop)
            parent_state = json.loads((parent_dir / "state.json").read_text(encoding="utf-8"))
            reg = parent_state["child_sessions"][0]
            self.assertEqual(reg["key"], child_key)
            self.assertEqual(reg["status"], "complete")
            self.assertTrue(reg.get("completed_at"))

            parent_stop = json.loads(_run_hook("stop_gate.py", {**parent_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(parent_stop["decision"], "allow", parent_stop)

    # Scenario 2: Child completion with write + validator evidence propagated once.
    def test_02_child_completion_with_evidence_propagates_without_duplication(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            self._isolate_anchors(ws)
            parent_dir, parent_payload = _init_parent(ws, "p-ev")
            child_dir, child_payload, _ = _spawn_and_claim(ws, parent_payload, "c-ev", prompt="Edit and test")
            target = ws / "module.py"
            target.write_text("value = 1\n", encoding="utf-8")
            env = _isolated_env(ws)
            old_home, old_up = os.environ.get("HOME"), os.environ.get("USERPROFILE")
            os.environ["HOME"] = env["HOME"]
            if "USERPROFILE" in env:
                os.environ["USERPROFILE"] = env["USERPROFILE"]
            try:
                evidence_chain.append_evidence(child_dir, {"source": "write", "file": str(target), "success": True})
            finally:
                if old_home is None:
                    os.environ.pop("HOME", None)
                else:
                    os.environ["HOME"] = old_home
                if old_up is None:
                    os.environ.pop("USERPROFILE", None)
                else:
                    os.environ["USERPROFILE"] = old_up
            _pass_validator(ws, child_dir, "AC1")

            child_stop = json.loads(_run_hook("stop_gate.py", {**child_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(child_stop["decision"], "allow", child_stop)
            parent_entries = child_session.load_evidence(parent_dir)
            self.assertTrue(any(e.get("source") == "write" and e.get("child_session") == child_dir.name for e in parent_entries))
            self.assertTrue(any(e.get("source") == "static_analysis" and e.get("child_session") == child_dir.name for e in parent_entries))
            # Parent must still validate after child write!
            parent_stop_before = json.loads(_run_hook("stop_gate.py", {**parent_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(parent_stop_before["decision"], "continue")
            _pass_validator(ws, parent_dir, "AC1")
            parent_stop_after = json.loads(_run_hook("stop_gate.py", {**parent_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(parent_stop_after["decision"], "allow", parent_stop_after)

    # Scenario 3: Read-only advisory child completion and repeated Stop hook.
    def test_03_read_only_child_completion_and_repeated_stop_hook(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            parent_dir, parent_payload = _init_parent(ws, "p-ro")
            _, child_payload, _ = _spawn_and_claim(ws, parent_payload, "c-ro", role="reviewer", read_only=True, prompt="Review code")
            _pass_validator(ws, parent_dir, "AC1")

            first = json.loads(_run_hook("stop_gate.py", {**child_payload, "fullyIdle": True}, cwd=ws).stdout)
            second = json.loads(_run_hook("stop_gate.py", {**child_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(first["decision"], "allow", first)
            self.assertEqual(second["decision"], "allow", second)
            parent_stop = json.loads(_run_hook("stop_gate.py", {**parent_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(parent_stop["decision"], "allow", parent_stop)

    # Scenario 4: Explicit child cancellation preserves evidence and avoids child loop.
    def test_04_explicit_child_cancellation(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            parent_dir, parent_payload = _init_parent(ws, "p-cancel")
            child_dir, child_payload, child_key = _spawn_and_claim(ws, parent_payload, "c-cancel", prompt="Cancelled work")
            _pass_validator(ws, child_dir, "AC1")
            _pass_validator(ws, parent_dir, "AC1")
            child_ev_before = (child_dir / "evidence.jsonl").read_text(encoding="utf-8")

            res = _run_cli("cancel-children", "--session-dir", str(parent_dir), "--child-key", child_key, "--reason", "user cancelled", cwd=ws)
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
            reg = json.loads((parent_dir / "state.json").read_text(encoding="utf-8"))["child_sessions"][0]
            self.assertEqual(reg["status"], "cancelled")
            self.assertEqual(reg["previous_status"], "incomplete")
            self.assertTrue(reg.get("evidence_preserved"))
            self.assertEqual((child_dir / "evidence.jsonl").read_text(encoding="utf-8"), child_ev_before)

            # Cancelled child Stop hook exits UNVERIFIED (never deadlocks, never claims verified PASS).
            child_stop = json.loads(_run_hook("stop_gate.py", {**child_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(child_stop["decision"], "allow", child_stop)
            self.assertEqual(set(child_stop), {"decision", "reason"})
            self.assertIn("UNVERIFIED", child_stop["reason"])

            # Parent is unblocked (its own validator passed).
            parent_stop = json.loads(_run_hook("stop_gate.py", {**parent_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(parent_stop["decision"], "allow", parent_stop)

    # Scenario 5: Forced child termination via manage_subagents(kill / kill_all).
    def test_05_forced_termination_via_manage_subagents_hook(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            parent_dir, parent_payload = _init_parent(ws, "p-kill")
            _, child1_payload, child1_key = _spawn_and_claim(ws, parent_payload, "c-kill-1", role="research", read_only=True, prompt="Child 1")
            _, child2_payload, child2_key = _spawn_and_claim(ws, parent_payload, "c-kill-2", role="research", read_only=True, prompt="Child 2")
            child3_dir, child3_payload, child3_key = _spawn_and_claim(ws, parent_payload, "c-kill-3", role="research", read_only=True, prompt="Child 3")
            # Complete child 3 first; kill_all must preserve it as "complete".
            self.assertEqual(json.loads(_run_hook("stop_gate.py", {**child3_payload, "fullyIdle": True}, cwd=ws).stdout)["decision"], "allow")
            _pass_validator(ws, parent_dir, "AC1")

            # Failed kill in a separate parent session must NOT cancel the child.
            fail_parent_dir, fail_parent_payload = _init_parent(ws, "p-kill-fail")
            _, _, fail_child_key = _spawn_and_claim(ws, fail_parent_payload, "c-kill-fail", role="research", read_only=True, prompt="Stay active")
            _run_hook("post_tool.py", {
                **fail_parent_payload,
                "toolCall": {"name": "manage_subagents", "args": {"Action": "kill", "ConversationIds": ["c-kill-fail"]}},
                "success": False,
                "error": "host error",
            }, cwd=ws)
            fail_statuses = {c["key"]: c["status"] for c in json.loads((fail_parent_dir / "state.json").read_text(encoding="utf-8"))["child_sessions"]}
            self.assertEqual(fail_statuses[fail_child_key], "incomplete")

            # manage_subagents list must NOT cancel active children.
            _run_hook("post_tool.py", {
                **parent_payload,
                "toolCall": {"name": "manage_subagents", "args": {"Action": "list"}},
                "success": True,
                "tool_output": "No active subagents.",
            }, cwd=ws)
            statuses = {c["key"]: c["status"] for c in json.loads((parent_dir / "state.json").read_text(encoding="utf-8"))["child_sessions"]}
            self.assertEqual(statuses[child1_key], "incomplete")

            # Successful kill with raw conversation ID reconciles child 1 ONLY and preserves parent validator freshness.
            _run_hook("post_tool.py", {
                **parent_payload,
                "toolCall": {"name": "manage_subagents", "args": {"Action": "kill", "ConversationIds": ["c-kill-1"]}},
                "success": True,
                "tool_output": "Killed 1 subagent(s).",
            }, cwd=ws)
            statuses = {c["key"]: c["status"] for c in json.loads((parent_dir / "state.json").read_text(encoding="utf-8"))["child_sessions"]}
            self.assertEqual(statuses[child1_key], "cancelled")
            self.assertEqual(statuses[child2_key], "incomplete")
            self.assertEqual(statuses[child3_key], "complete")

            # Parent still blocked because child 2 is active.
            mid_stop = json.loads(_run_hook("stop_gate.py", {**parent_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(mid_stop["decision"], "continue")
            self.assertIn(child2_key, mid_stop["reason"])

            # kill_all cancels child 2 and preserves child 3 as complete.
            _run_hook("post_tool.py", {
                **parent_payload,
                "toolCall": {"name": "manage_subagents", "args": {"Action": "kill_all"}},
                "success": True,
            }, cwd=ws)
            statuses = {c["key"]: c["status"] for c in json.loads((parent_dir / "state.json").read_text(encoding="utf-8"))["child_sessions"]}
            self.assertEqual(statuses[child2_key], "cancelled")
            self.assertEqual(statuses[child3_key], "complete")
            self.assertTrue(child3_dir.is_dir())

            # Parent Stop hook now allows cleanly without re-running validators!
            final_stop = json.loads(_run_hook("stop_gate.py", {**parent_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(final_stop["decision"], "allow", final_stop)

    # Scenario 6 & 14: Parent stop with genuinely incomplete child stays blocked past circuit breaker.
    def test_06_14_parent_blocked_with_genuinely_incomplete_child(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            parent_dir, parent_payload = _init_parent(ws, "p-inc")
            _, _, child_key = _spawn_and_claim(ws, parent_payload, "c-inc", role="research", read_only=True, prompt="Still running")
            _pass_validator(ws, parent_dir, "AC1")

            for _ in range(5):
                stop = json.loads(_run_hook("stop_gate.py", {**parent_payload, "fullyIdle": True}, cwd=ws).stdout)
                self.assertEqual(stop["decision"], "continue", stop)
                self.assertIn(child_key, stop["reason"])
                self.assertIn("reconcile-children", stop["reason"])
                self.assertIn("cancel-children", stop["reason"])

    # Scenario 7: Repeated kill operations are idempotent and preserve original metadata.
    def test_07_repeated_kill_operations_are_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            parent_dir, parent_payload = _init_parent(ws, "p-rkill")
            _, _, child_key = _spawn_and_claim(ws, parent_payload, "c-rkill", role="research", read_only=True, prompt="Kill twice")
            _run_hook("post_tool.py", {
                **parent_payload,
                "toolCall": {"name": "manage_subagents", "args": {"Action": "kill", "ConversationIds": ["c-rkill"]}},
                "success": True,
            }, cwd=ws)
            first_reg = json.loads((parent_dir / "state.json").read_text(encoding="utf-8"))["child_sessions"][0]
            _run_hook("post_tool.py", {
                **parent_payload,
                "toolCall": {"name": "manage_subagents", "args": {"Action": "kill", "ConversationIds": ["c-rkill"]}},
                "success": True,
            }, cwd=ws)
            second_reg = json.loads((parent_dir / "state.json").read_text(encoding="utf-8"))["child_sessions"][0]
            self.assertEqual(second_reg["cancelled_at"], first_reg["cancelled_at"])
            self.assertEqual(second_reg["terminal_reason"], first_reg["terminal_reason"])
            self.assertEqual(
                child_session.cancel_children(parent_dir, child_key=child_key, allow_already_terminal=True),
                [],
            )

    # Scenario 8: Repeated handoff operations are idempotent; tampered evidence still fails.
    def test_08_repeated_handoff_idempotent_and_tamper_checked(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            self._isolate_anchors(ws)
            parent_dir, parent_payload = _init_parent(ws, "p-rhandoff")
            child_dir, _, _ = _spawn_and_claim(ws, parent_payload, "c-rhandoff", prompt="Handoff twice")
            _pass_validator(ws, child_dir, "AC1")

            old_root = child_session.SESSION_ROOT
            child_session.SESSION_ROOT = parent_dir.parent
            try:
                child_session.complete_child_handoff(parent_dir, child_dir, ["AC1"])
                ev_after_first = child_session.load_evidence(parent_dir)
                child_session.complete_child_handoff(parent_dir, child_dir, ["AC1"])
                ev_after_second = child_session.load_evidence(parent_dir)
                self.assertEqual(len(ev_after_second), len(ev_after_first))

                # Tampering completed child evidence (forging a hashed entry) must still fail closed.
                orig_lines = (child_dir / "evidence.jsonl").read_text(encoding="utf-8").splitlines()
                tampered = json.loads(orig_lines[-1])
                tampered["command"] = [sys.executable, "-c", "print('forged')"]
                orig_lines[-1] = json.dumps(tampered)
                (child_dir / "evidence.jsonl").write_text("\n".join(orig_lines) + "\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "invalid"):
                    child_session.complete_child_handoff(parent_dir, child_dir, ["AC1"])
            finally:
                child_session.SESSION_ROOT = old_root

    # Scenario 9: Child process crash leaves partial evidence preserved without credit.
    def test_09_child_process_crash_recovery_preserves_evidence(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            parent_dir, parent_payload = _init_parent(ws, "p-ccrash")
            child_dir, _, child_key = _spawn_and_claim(ws, parent_payload, "c-ccrash", prompt="Crash mid-task")
            # Simulate partial crash output in child evidence without Stop hook running.
            (child_dir / "evidence.jsonl").write_text('{"source":"read","file":"x.py"}\n', encoding="utf-8")
            _pass_validator(ws, parent_dir, "AC1")

            parent_stop_before = json.loads(_run_hook("stop_gate.py", {**parent_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(parent_stop_before["decision"], "continue")

            rec = _run_cli(
                "reconcile-children", "--session-dir", str(parent_dir),
                "--no-active", "--reason", "child process crashed", cwd=ws,
            )
            self.assertEqual(rec.returncode, 0, rec.stderr or rec.stdout)
            data = json.loads(rec.stdout)
            self.assertEqual(data["cancelled"], [child_key])
            self.assertTrue((child_dir / "evidence.jsonl").is_file())
            self.assertIn("x.py", (child_dir / "evidence.jsonl").read_text(encoding="utf-8"))
            parent_stop_after = json.loads(_run_hook("stop_gate.py", {**parent_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(parent_stop_after["decision"], "allow", parent_stop_after)

    # Scenario 10: Parent process crash mid-handoff recovers idempotently without duplicating evidence.
    def test_10_parent_process_crash_recovery_and_interrupted_handoff(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            self._isolate_anchors(ws)
            parent_dir, parent_payload = _init_parent(ws, "p-pcrash")
            child_dir, _, child_key = _spawn_and_claim(ws, parent_payload, "c-pcrash", prompt="Interrupted parent")
            _pass_validator(ws, child_dir, "AC1")

            # Simulate crash right after _propagate_child_evidence but before state.json save.
            child_contract = json.loads((child_dir / "contract.json").read_text(encoding="utf-8"))
            child_session._propagate_child_evidence(parent_dir, child_dir, child_contract, ["AC1"])
            count_before = len(child_session.load_evidence(parent_dir))

            old_root = child_session.SESSION_ROOT
            child_session.SESSION_ROOT = parent_dir.parent
            try:
                child_session.complete_child_handoff(parent_dir, child_dir, ["AC1"])
            finally:
                child_session.SESSION_ROOT = old_root
            count_after = len(child_session.load_evidence(parent_dir))
            self.assertEqual(count_after, count_before)
            self.assertEqual(child_session.incomplete_children(parent_dir), [])

            # Truncated parent state.json still allows resume_session recovery.
            (parent_dir / "state.json").write_text("{truncated", encoding="utf-8")
            resume = _run_hook("resume_session.py", None, cwd=ws, args=("--session-dir", str(parent_dir)))
            self.assertEqual(resume.returncode, 0, resume.stderr or resume.stdout)
            recovered = json.loads(resume.stdout)
            self.assertTrue(recovered.get("recovery_warnings"))
            self.assertNotIn(child_key, recovered.get("completed_criteria", []))

    # Scenario 11: Missing child evidence still blocks handoff and Stop hook.
    def test_11_missing_child_evidence_still_blocks_handoff(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            parent_dir, parent_payload = _init_parent(ws, "p-noev")
            child_dir, child_payload, child_key = _spawn_and_claim(ws, parent_payload, "c-noev", prompt="Need AC1")
            _pass_validator(ws, parent_dir, "AC1")

            child_stop = json.loads(_run_hook("stop_gate.py", {**child_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(child_stop["decision"], "continue", child_stop)
            parent_stop = json.loads(_run_hook("stop_gate.py", {**parent_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(parent_stop["decision"], "continue", parent_stop)
            self.assertIn(child_key, parent_stop["reason"])

            old_root = child_session.SESSION_ROOT
            child_session.SESSION_ROOT = parent_dir.parent
            try:
                with self.assertRaisesRegex(ValueError, "no fresh PASS"):
                    child_session.complete_child_handoff(parent_dir, child_dir, ["AC1"])
            finally:
                child_session.SESSION_ROOT = old_root

    # Scenario 12: Orphaned persisted child records (missing dir, expired, legacy no-expiry).
    def test_12_orphaned_persisted_child_record_inspection_and_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            parent_dir, parent_payload = _init_parent(ws, "p-orphan")
            _pass_validator(ws, parent_dir, "AC1")
            state = json.loads((parent_dir / "state.json").read_text(encoding="utf-8"))
            state["child_sessions"] = [
                {
                    "key": "conversation-missingdir000000000000",
                    "status": "incomplete",
                    "criteria": ["AC1"],
                },
                {
                    "key": "conversation-expired000000000000000",
                    "status": "incomplete",
                    "criteria": [],
                    "expires_at": (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat(),
                },
            ]
            (parent_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")

            dry = _run_cli("reconcile-children", "--session-dir", str(parent_dir), "--dry-run", cwd=ws)
            self.assertEqual(dry.returncode, 0, dry.stderr or dry.stdout)
            hints = {c["key"]: c["orphaned_hint"] for c in json.loads(dry.stdout)["children"]}
            self.assertEqual(hints["conversation-missingdir000000000000"], "missing_session_dir")
            self.assertEqual(hints["conversation-expired000000000000000"], "expired")

            applied = _run_cli(
                "reconcile-children", "--session-dir", str(parent_dir),
                "--no-active", "--reason", "host reported zero active subagents", cwd=ws,
            )
            self.assertEqual(applied.returncode, 0, applied.stderr or applied.stdout)
            parent_stop = json.loads(_run_hook("stop_gate.py", {**parent_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(parent_stop["decision"], "allow", parent_stop)

    def test_15_review_hardening_edge_cases(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            parent_dir, parent_payload = _init_parent(ws, "p-edge")
            child_done_dir, child_done_payload, child_done_key = _spawn_and_claim(
                ws, parent_payload, "c-done", role="research", read_only=True, prompt="Finish first"
            )
            child_to_dir, child_to_payload, child_to_key = _spawn_and_claim(
                ws, parent_payload, "c-to", role="research", read_only=True, prompt="Time out"
            )
            # Complete first child.
            self.assertEqual(
                json.loads(_run_hook("stop_gate.py", {**child_done_payload, "fullyIdle": True}, cwd=ws).stdout)["decision"],
                "allow",
            )
            # (a) Tampered completed child contract must NOT be trusted by child_registration_status or stop_gate.
            orig_contract = (child_done_dir / "contract.json").read_text(encoding="utf-8")
            tampered = json.loads(orig_contract)
            tampered["objective"] = "spoof"
            tampered["allowed_write_scope"] = [str(ws)]
            (child_done_dir / "contract.json").write_text(json.dumps(tampered), encoding="utf-8")
            spoof_stop = json.loads(_run_hook("stop_gate.py", {**child_done_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(spoof_stop["decision"], "continue", spoof_stop)
            (child_done_dir / "contract.json").write_text(orig_contract, encoding="utf-8")

            # (b) Explicit kill targeting an already-complete child preserves "complete".
            _run_hook("post_tool.py", {
                **parent_payload,
                "toolCall": {"name": "manage_subagents", "args": {"Action": "kill", "ConversationIds": ["c-done"]}},
                "success": True,
                "tool_output": "Killed 1 subagent(s).",
            }, cwd=ws)
            statuses = {c["key"]: c["status"] for c in json.loads((parent_dir / "state.json").read_text(encoding="utf-8"))["child_sessions"]}
            self.assertEqual(statuses[child_done_key], "complete")

            # (c) Omitted success/error with failure indicator in tool_output does NOT cancel.
            _run_hook("post_tool.py", {
                **parent_payload,
                "toolCall": {"name": "manage_subagents", "args": {"Action": "kill", "ConversationId": "c-to"}},
                "tool_output": "Error: failed to kill subagent",
            }, cwd=ws)
            statuses = {c["key"]: c["status"] for c in json.loads((parent_dir / "state.json").read_text(encoding="utf-8"))["child_sessions"]}
            self.assertEqual(statuses[child_to_key], "incomplete")

            # (d) Timed-out child exits stop_gate as UNVERIFIED (no infinite loop).
            state = json.loads((parent_dir / "state.json").read_text(encoding="utf-8"))
            next(c for c in state["child_sessions"] if c["key"] == child_to_key)["expires_at"] = (
                datetime.now(timezone.utc) - timedelta(seconds=60)
            ).isoformat()
            (parent_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
            child_session.expire_children(parent_dir)
            to_stop = json.loads(_run_hook("stop_gate.py", {**child_to_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(to_stop["decision"], "allow", to_stop)
            self.assertEqual(set(to_stop), {"decision", "reason"})
            self.assertIn("UNVERIFIED", to_stop["reason"])

            # (e) Conflicting CLI flags (--no-active + --active-id) rejected with non-zero exit.
            conflict = _run_cli(
                "reconcile-children", "--session-dir", str(parent_dir),
                "--no-active", "--active-id", child_done_key, cwd=ws,
            )
            self.assertNotEqual(conflict.returncode, 0)

            # (f) Unmatched child_key raises ValueError when not dry-run.
            with self.assertRaisesRegex(ValueError, "no child registration matches"):
                child_session.reconcile_orphaned_children(parent_dir, child_key="missing-child")
            self.assertTrue(child_to_dir.is_dir())


if __name__ == "__main__":
    unittest.main()
