"""Windows cross-process session locking and lifecycle regression tests.

Covers the Windows session-locking failures observed during the Hull 9e
Chapter 4 independent review:
- Issue A: child completion handoff failure under .state.lock contention
- Issue B: child expiry / stop_gate misreporting lock errors as invalid state
- Issue C: silent delegation registration failure causing standalone
  provisional root bootstrap (parent_session: null)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import child_session
import evidence_chain
from evidence_chain import LockAcquisitionError, anchor_path, verify_with_anchor
from session_context import conversation_key


def isolated_env(home_root: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    home = str(home_root / ".test-home")
    env["HOME"] = home
    if os.name == "nt":
        env["USERPROFILE"] = home
    if extra:
        env.update(extra)
    return env


def run_hook(
    script: str,
    payload: dict | None,
    *,
    cwd: Path,
    home_root: Path,
    args: tuple[str, ...] = (),
    extra_env: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        input=json.dumps(payload) if payload is not None else None,
        text=True,
        capture_output=True,
        cwd=cwd,
        env=isolated_env(home_root, extra_env),
        timeout=timeout,
        check=False,
    )


def init_parent_session(workspace: Path, conv_id: str, contract: dict) -> Path:
    res = run_hook(
        "init_session.py",
        None,
        cwd=workspace,
        home_root=workspace,
        args=("--conversation-id", conv_id, "--contract-json", json.dumps(contract)),
    )
    if res.returncode != 0:
        raise AssertionError(f"init_session failed: {res.stderr or res.stdout}")
    return workspace / json.loads(res.stdout)["session_dir"]


def start_lock_holder(session_dir: Path, timeout: float = 30.0) -> subprocess.Popen[str]:
    code = (
        f"import pathlib, sys\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        f"from child_session import state_lock\n"
        f"with state_lock(pathlib.Path(sys.argv[1]), timeout={timeout!r}):\n"
        f"    print('LOCKED', flush=True)\n"
        f"    sys.stdin.readline()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code, str(session_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    line = proc.stdout.readline().strip() if proc.stdout else ""
    if line != "LOCKED":
        out, err = proc.communicate(timeout=5)
        raise AssertionError(f"lock holder failed to acquire: line={line!r} out={out!r} err={err!r}")
    return proc


def stop_proc(proc: subprocess.Popen[str], *, kill: bool = False) -> None:
    try:
        if proc.poll() is None:
            if kill:
                proc.kill()
            elif proc.stdin:
                try:
                    proc.stdin.write("release\n")
                    proc.stdin.flush()
                except OSError:
                    proc.kill()
            else:
                proc.kill()
        proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate(timeout=5)


def formal_parent_contract(workspace: Path) -> dict:
    return {
        "mode": "implement",
        "objective": "Windows lifecycle verification",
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


@unittest.skipUnless(os.name == "nt", "Windows session locking regression suite")
class WindowsLockingTests(unittest.TestCase):
    def test_concurrent_lock_acquisition_zero_and_legacy_one_byte(self):
        for initial_bytes in (None, b"\x00"):
            with self.subTest(initial_bytes=initial_bytes), tempfile.TemporaryDirectory() as td:
                parent = Path(td) / "parent"
                parent.mkdir()
                (parent / "state.json").write_text(json.dumps({"count": 0, "child_sessions": []}), encoding="utf-8")
                if initial_bytes is not None:
                    (parent / ".state.lock").write_bytes(initial_bytes)
                worker = (
                    f"import pathlib, sys\n"
                    f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
                    f"from child_session import state_lock, load_state, save_state\n"
                    f"p = pathlib.Path(sys.argv[1])\n"
                    f"for _ in range(25):\n"
                    f"    with state_lock(p):\n"
                    f"        s = load_state(p)\n"
                    f"        s['count'] += 1\n"
                    f"        save_state(p, s)\n"
                    f"print('OK')\n"
                )
                procs = [
                    subprocess.Popen([sys.executable, "-c", worker, str(parent)],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    for _ in range(8)
                ]
                try:
                    for proc in procs:
                        out, err = proc.communicate(timeout=30)
                        self.assertEqual(proc.returncode, 0, err or out)
                finally:
                    for proc in procs:
                        stop_proc(proc, kill=True)
                state = json.loads((parent / "state.json").read_text(encoding="utf-8"))
                self.assertEqual(state["count"], 200)
                if initial_bytes is None:
                    self.assertEqual((parent / ".state.lock").stat().st_size, 0)

    def test_concurrent_locked_writers_and_unlocked_readers(self):
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td) / "parent"
            parent.mkdir()
            (parent / "state.json").write_text(json.dumps({"count": 0, "child_sessions": []}), encoding="utf-8")
            writer = (
                f"import pathlib, sys\n"
                f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
                f"from child_session import state_lock, load_state, save_state\n"
                f"p = pathlib.Path(sys.argv[1])\n"
                f"for _ in range(60):\n"
                f"    with state_lock(p):\n"
                f"        s = load_state(p)\n"
                f"        s['count'] += 1\n"
                f"        save_state(p, s)\n"
                f"print('WRITER_OK')\n"
            )
            reader = (
                f"import pathlib, sys\n"
                f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
                f"from child_session import load_state\n"
                f"p = pathlib.Path(sys.argv[1])\n"
                f"for _ in range(250):\n"
                f"    data = load_state(p)\n"
                f"    assert isinstance(data.get('count'), int)\n"
                f"print('READER_OK')\n"
            )
            writers = [
                subprocess.Popen([sys.executable, "-c", writer, str(parent)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                for _ in range(3)
            ]
            readers = [
                subprocess.Popen([sys.executable, "-c", reader, str(parent)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                for _ in range(4)
            ]
            try:
                for proc in writers:
                    out, err = proc.communicate(timeout=30)
                    self.assertEqual(proc.returncode, 0, err or out)
                for proc in readers:
                    out, err = proc.communicate(timeout=30)
                    self.assertEqual(proc.returncode, 0, err or out)
            finally:
                for proc in writers + readers:
                    stop_proc(proc, kill=True)
            state = json.loads((parent / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["count"], 180)

    def test_file_share_read_only_holder_does_not_break_lock_acquisition(self):
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td) / "parent"
            parent.mkdir()
            lock_file = parent / ".state.lock"
            lock_file.write_bytes(b"")
            (parent / "state.json").write_text(json.dumps({"ok": False}), encoding="utf-8")
            # Simulate OneDrive/Defender holding FILE_SHARE_READ only (no write share).
            share_holder = subprocess.Popen(
                [sys.executable, "-c",
                 "import ctypes, sys; k = ctypes.windll.kernel32; "
                 "h = k.CreateFileW(sys.argv[1], 0x80000000, 1, None, 3, 0x80, None); "
                 "assert h not in (0, -1, 0xffffffffffffffff); "
                 "print('OPEN', flush=True); sys.stdin.readline(); k.CloseHandle(h)",
                 str(lock_file)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                assert share_holder.stdout is not None
                self.assertEqual(share_holder.stdout.readline().strip(), "OPEN")
                with child_session.state_lock(parent, timeout=1.0):
                    # While we hold LockFileEx on the RO fallback handle, another process must block.
                    contender = subprocess.run(
                        [sys.executable, "-c",
                         f"import pathlib, sys; sys.path.insert(0, {str(SCRIPTS)!r}); "
                         "from evidence_chain import LockAcquisitionError, file_lock\n"
                         "try:\n"
                         "    with file_lock(pathlib.Path(sys.argv[1]), timeout=0.2):\n"
                         "        sys.exit(2)\n"
                         "except LockAcquisitionError:\n"
                         "    print('BLOCKED')\n",
                         str(lock_file)],
                        capture_output=True, text=True, timeout=5,
                    )
                    self.assertEqual(contender.returncode, 0, contender.stderr or contender.stdout)
                    self.assertIn("BLOCKED", contender.stdout)
                    child_session.save_state(parent, {"ok": True})
            finally:
                stop_proc(share_holder)
            self.assertTrue(json.loads((parent / "state.json").read_text(encoding="utf-8"))["ok"])

    def test_bounded_timeout_and_exception_release(self):
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td) / "parent"
            parent.mkdir()
            (parent / "state.json").write_text("{}", encoding="utf-8")
            holder = start_lock_holder(parent)
            try:
                start = time.monotonic()
                with self.assertRaises(LockAcquisitionError) as ctx:
                    with child_session.state_lock(parent, timeout=0.35):
                        pass
                elapsed = time.monotonic() - start
                self.assertLess(elapsed, 2.0)
                self.assertEqual(ctx.exception.lock_path, parent / ".state.lock")
            finally:
                stop_proc(holder)

            # Exception inside critical section must immediately release the lock.
            with self.assertRaisesRegex(RuntimeError, "boom"):
                with child_session.state_lock(parent, timeout=1.0):
                    raise RuntimeError("boom")
            next_proc = start_lock_holder(parent, timeout=1.0)
            stop_proc(next_proc)

    def test_process_termination_releases_lock_immediately(self):
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td) / "parent"
            parent.mkdir()
            (parent / "state.json").write_text(json.dumps({"recovered": False}), encoding="utf-8")
            holder = start_lock_holder(parent)
            stop_proc(holder, kill=True)  # TerminateProcess without finally/unlock
            start = time.monotonic()
            with child_session.state_lock(parent, timeout=1.0):
                state = child_session.load_state(parent)
                state["recovered"] = True
                child_session.save_state(parent, state)
            self.assertLess(time.monotonic() - start, 1.0)
            self.assertTrue(json.loads((parent / "state.json").read_text(encoding="utf-8"))["recovered"])


@unittest.skipUnless(os.name == "nt", "Windows session lifecycle regression suite")
class WindowsSessionLifecycleTests(unittest.TestCase):
    def _spawn_and_claim(self, workspace: Path, parent_id: str, child_id: str, *, role: str = "reviewer", prompt: str = "Inspect chapter"):
        parent_contract = formal_parent_contract(workspace)
        parent_dir = init_parent_session(workspace, parent_id, parent_contract)
        parent_payload = {"conversationId": parent_id, "workspacePaths": [str(workspace)]}
        spawn_payload = {
            **parent_payload,
            "toolCall": {
                "name": "invoke_subagent",
                "args": {"Subagents": [{"Role": role, "Prompt": prompt}]},
            },
        }
        spawn_res = run_hook("pre_tool.py", spawn_payload, cwd=workspace, home_root=workspace)
        self.assertEqual(spawn_res.returncode, 0, spawn_res.stderr)
        spawn_decision = json.loads(spawn_res.stdout)
        self.assertEqual(spawn_decision["decision"], "allow", spawn_decision)
        child_prompt = spawn_decision["overwrite"]["Subagents"][0]["Prompt"]
        self.assertIn("[GRAVITAS-CHILD:", child_prompt)

        child_payload = {
            "conversationId": child_id,
            "workspacePaths": [str(workspace)],
            "lastUserInput": child_prompt,
        }
        start_res = run_hook("session_start.py", child_payload, cwd=workspace, home_root=workspace)
        self.assertEqual(start_res.returncode, 0, start_res.stderr)
        child_key = conversation_key(child_payload)
        assert child_key is not None
        child_dir = workspace / ".gravitas" / "sessions" / child_key
        return parent_dir, parent_payload, child_dir, child_payload

    def test_child_registration_and_handoff_complete_with_stop_gate_log(self):
        with tempfile.TemporaryDirectory() as td:
            workspace = Path(td)
            parent_dir, parent_payload, child_dir, child_payload = self._spawn_and_claim(
                workspace, "win-parent-handoff", "win-child-handoff", role="coder", prompt="Implement AC1"
            )
            child_contract = json.loads((child_dir / "contract.json").read_text(encoding="utf-8"))
            self.assertEqual(child_contract["parent_session"], parent_dir.name)
            self.assertFalse(child_contract.get("provisional", False))

            # Run child owned validator
            val = run_hook(
                "validator_runner.py",
                None,
                cwd=workspace,
                home_root=workspace,
                args=("--session-dir", str(child_dir), "--validator-id", "unit", "--criterion-id", "AC1",
                      "--", sys.executable, "-c", "pass"),
            )
            self.assertEqual(val.returncode, 0, val.stderr or val.stdout)

            # Trigger concurrent parent post_invocation while child runs stop_gate
            post_inv = subprocess.Popen(
                [sys.executable, str(SCRIPTS / "post_invocation.py")],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, cwd=workspace, env=isolated_env(workspace),
            )
            stop_res = run_hook("stop_gate.py", {**child_payload, "fullyIdle": True},
                                cwd=workspace, home_root=workspace)
            post_out, post_err = post_inv.communicate(input=json.dumps(parent_payload), timeout=15)
            self.assertEqual(post_inv.returncode, 0, post_err or post_out)
            self.assertEqual(stop_res.returncode, 0, stop_res.stderr)
            self.assertEqual(json.loads(stop_res.stdout)["decision"], "allow", stop_res.stdout)
            self.assertTrue((child_dir / "stop_gate.log").is_file())

            parent_state = json.loads((parent_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(parent_state["child_sessions"][0]["status"], "complete")

            # Verify parent and child evidence chains & anchors remain intact
            env = isolated_env(workspace)
            old_home, old_up = os.environ.get("HOME"), os.environ.get("USERPROFILE")
            os.environ["HOME"] = env["HOME"]
            os.environ["USERPROFILE"] = env["USERPROFILE"]
            try:
                self.assertEqual(verify_with_anchor(child_dir), (True, "chain valid; ledger head anchored"))
                self.assertEqual(verify_with_anchor(parent_dir), (True, "chain valid; ledger head anchored"))
            finally:
                if old_home is None:
                    os.environ.pop("HOME", None)
                else:
                    os.environ["HOME"] = old_home
                if old_up is None:
                    os.environ.pop("USERPROFILE", None)
                else:
                    os.environ["USERPROFILE"] = old_up

    def test_issue_a_child_handoff_lock_contention_writes_stop_gate_log(self):
        with tempfile.TemporaryDirectory() as td:
            workspace = Path(td)
            parent_dir, _, child_dir, child_payload = self._spawn_and_claim(
                workspace, "win-parent-a", "win-child-a", role="research", prompt="Advisory review"
            )
            holder = start_lock_holder(parent_dir)
            try:
                stop_res = run_hook(
                    "stop_gate.py",
                    {**child_payload, "fullyIdle": True},
                    cwd=workspace,
                    home_root=workspace,
                    extra_env={"GRAVITAS_LOCK_TIMEOUT": "0.3"},
                    timeout=10.0,
                )
            finally:
                stop_proc(holder)
            self.assertEqual(stop_res.returncode, 0, stop_res.stderr)
            decision = json.loads(stop_res.stdout)
            self.assertEqual(decision["decision"], "continue", decision)
            self.assertIn("lock", decision["reason"].lower())
            self.assertTrue((child_dir / "stop_gate.log").is_file())
            log_text = (child_dir / "stop_gate.log").read_text(encoding="utf-8")
            self.assertIn("lock", log_text.lower())

    def test_issue_b_stop_gate_distinguishes_lock_error_from_corrupt_state_and_expires_child(self):
        with tempfile.TemporaryDirectory() as td:
            workspace = Path(td)
            parent_dir, parent_payload, _, _ = self._spawn_and_claim(
                workspace, "win-parent-b", "win-child-b", role="research", prompt="Expiring review"
            )
            # Run parent validator so only child status gates stop_gate
            val = run_hook(
                "validator_runner.py",
                None,
                cwd=workspace,
                home_root=workspace,
                args=("--session-dir", str(parent_dir), "--validator-id", "unit", "--criterion-id", "AC1",
                      "--", sys.executable, "-c", "pass"),
            )
            self.assertEqual(val.returncode, 0, val.stderr or val.stdout)

            # 1) Held lock MUST report lock contention, NOT "child session state is invalid"
            holder = start_lock_holder(parent_dir)
            try:
                locked_res = run_hook(
                    "stop_gate.py",
                    {**parent_payload, "fullyIdle": True},
                    cwd=workspace,
                    home_root=workspace,
                    extra_env={"GRAVITAS_LOCK_TIMEOUT": "0.3"},
                    timeout=10.0,
                )
            finally:
                stop_proc(holder)
            locked_decision = json.loads(locked_res.stdout)
            self.assertEqual(locked_decision["decision"], "continue", locked_decision)
            self.assertIn("lock", locked_decision["reason"].lower())
            self.assertNotIn("state is invalid", locked_decision["reason"].lower())

            # 2) Once lock is released and TTL expires, expire_children marks child timed_out and allows stop
            state = json.loads((parent_dir / "state.json").read_text(encoding="utf-8"))
            state["child_sessions"][0]["expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
            (parent_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
            expired_res = run_hook("stop_gate.py", {**parent_payload, "fullyIdle": True},
                                   cwd=workspace, home_root=workspace)
            expired_decision = json.loads(expired_res.stdout)
            self.assertEqual(expired_decision["decision"], "allow", expired_decision)
            updated_state = json.loads((parent_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(updated_state["child_sessions"][0]["status"], "timed_out")

            # 3) Genuinely corrupt state.json MUST still report invalid state
            (parent_dir / "state.json").write_text("{corrupt", encoding="utf-8")
            corrupt_res = run_hook("stop_gate.py", {**parent_payload, "fullyIdle": True},
                                   cwd=workspace, home_root=workspace)
            corrupt_decision = json.loads(corrupt_res.stdout)
            self.assertEqual(corrupt_decision["decision"], "continue", corrupt_decision)
            self.assertIn("invalid", corrupt_decision["reason"].lower())

    def test_issue_c_failed_delegation_denies_and_never_bootstraps_provisional(self):
        with tempfile.TemporaryDirectory() as td:
            workspace = Path(td)
            parent_dir = init_parent_session(workspace, "win-parent-c", formal_parent_contract(workspace))
            spawn_payload = {
                "conversationId": "win-parent-c",
                "workspacePaths": [str(workspace)],
                "toolCall": {
                    "name": "invoke_subagent",
                    "args": {"Subagents": [{"Role": "reviewer", "Prompt": "Phase 2 review"}]},
                },
            }
            # 1) Held parent lock during invoke_subagent MUST deny fail-closed (no silent modified=[])
            holder = start_lock_holder(parent_dir)
            try:
                denied_res = run_hook(
                    "pre_tool.py",
                    spawn_payload,
                    cwd=workspace,
                    home_root=workspace,
                    extra_env={"GRAVITAS_LOCK_TIMEOUT": "0.3"},
                    timeout=10.0,
                )
            finally:
                stop_proc(holder)
            self.assertEqual(denied_res.returncode, 0, denied_res.stderr)
            denied = json.loads(denied_res.stdout)
            self.assertEqual(denied["decision"], "deny", denied)
            self.assertIn("lock", denied["reason"].lower())
            self.assertNotIn("overwrite", denied)
            pending_dir = workspace / ".gravitas" / "pending-children"
            self.assertEqual(list(pending_dir.glob("child-*.json")) if pending_dir.exists() else [], [])

            # 2) Spawn succeeds once lock released; child claim blocked by held parent lock MUST NOT
            #    bootstrap a standalone provisional root session (parent_session: null)
            ok_spawn = run_hook("pre_tool.py", spawn_payload, cwd=workspace, home_root=workspace)
            spawn_decision = json.loads(ok_spawn.stdout)
            self.assertEqual(spawn_decision["decision"], "allow", spawn_decision)
            child_prompt = spawn_decision["overwrite"]["Subagents"][0]["Prompt"]
            child_payload = {
                "conversationId": "win-child-c",
                "workspacePaths": [str(workspace)],
                "lastUserInput": child_prompt,
            }
            holder2 = start_lock_holder(parent_dir)
            try:
                start_res = run_hook(
                    "session_start.py",
                    child_payload,
                    cwd=workspace,
                    home_root=workspace,
                    extra_env={"GRAVITAS_LOCK_TIMEOUT": "0.3"},
                    timeout=10.0,
                )
                self.assertEqual(start_res.returncode, 0, start_res.stderr)
                child_key = conversation_key(child_payload)
                assert child_key is not None
                child_dir = workspace / ".gravitas" / "sessions" / child_key
                self.assertFalse((child_dir / "contract.json").exists())

                pre_res = run_hook(
                    "pre_tool.py",
                    {**child_payload, "stepIdx": 1, "toolCall": {"name": "write_to_file", "args": {"TargetFile": "x.py"}}},
                    cwd=workspace,
                    home_root=workspace,
                    extra_env={"GRAVITAS_LOCK_TIMEOUT": "0.3"},
                    timeout=10.0,
                )
                pre_decision = json.loads(pre_res.stdout)
                self.assertEqual(pre_decision["decision"], "deny", pre_decision)
                self.assertIn("lock", pre_decision["reason"].lower())
                self.assertFalse((child_dir / "contract.json").exists())
            finally:
                stop_proc(holder2)

            # 3) Once parent lock releases, retry claim binds child under the correct parent!
            retry_start = run_hook("session_start.py", child_payload, cwd=workspace, home_root=workspace)
            self.assertEqual(retry_start.returncode, 0, retry_start.stderr)
            child_contract = json.loads((child_dir / "contract.json").read_text(encoding="utf-8"))
            self.assertEqual(child_contract["parent_session"], parent_dir.name)
            self.assertFalse(child_contract.get("provisional", False))

    def test_interrupted_session_recovery_and_evidence_integrity(self):
        with tempfile.TemporaryDirectory() as td:
            workspace = Path(td)
            parent_dir, _, child_dir, _ = self._spawn_and_claim(
                workspace, "win-parent-rec", "win-child-rec", role="coder", prompt="Recoverable child"
            )
            # Simulate interrupted parent append + concurrent child append processes
            worker = (
                f"import hashlib, os, pathlib, sys\n"
                f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
                f"from evidence_chain import append_evidence\n"
                f"session = pathlib.Path(sys.argv[1])\n"
                f"wid = sys.argv[2]\n"
                f"for i in range(5):\n"
                f"    name = f'{{wid}}-{{i}}.py'\n"
                f"    digest = hashlib.sha256(name.encode('utf-8')).hexdigest()\n"
                f"    append_evidence(session, {{'source': 'read', 'file': name, 'file_sha256': digest}})\n"
            )
            env = isolated_env(workspace)
            procs = [
                subprocess.Popen([sys.executable, "-c", worker, str(parent_dir), f"p{i}"],
                                 env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                for i in range(4)
            ]
            for proc in procs:
                out, err = proc.communicate(timeout=30)
                self.assertEqual(proc.returncode, 0, err or out)

            # Corrupt state.json to simulate crash; resume_session.py must still recover evidence context
            (parent_dir / "state.json").write_text("{truncated", encoding="utf-8")
            resume = run_hook("resume_session.py", None, cwd=workspace, home_root=workspace,
                              args=("--session-dir", str(parent_dir)))
            self.assertEqual(resume.returncode, 0, resume.stderr or resume.stdout)
            recovered = json.loads(resume.stdout)
            self.assertTrue(recovered["summary"]["evidence_integrity"]["valid"], recovered["summary"]["evidence_integrity"])
            self.assertEqual(len(recovered["read_files"]), 20)
            self.assertTrue(recovered.get("recovery_warnings"))

            old_home, old_up = os.environ.get("HOME"), os.environ.get("USERPROFILE")
            os.environ["HOME"] = env["HOME"]
            os.environ["USERPROFILE"] = env["USERPROFILE"]
            try:
                self.assertEqual(verify_with_anchor(parent_dir), (True, "chain valid; ledger head anchored"))
                self.assertEqual(len(anchor_path(parent_dir).read_text(encoding="utf-8").splitlines()), 20)
                self.assertEqual(verify_with_anchor(child_dir), (True, "no anchored evidence"))
            finally:
                if old_home is None:
                    os.environ.pop("HOME", None)
                else:
                    os.environ["HOME"] = old_home
                if old_up is None:
                    os.environ.pop("USERPROFILE", None)
                else:
                    os.environ["USERPROFILE"] = old_up


if __name__ == "__main__":
    unittest.main()
