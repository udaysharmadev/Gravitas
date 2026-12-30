"""Permanent regression tests for Windows Job Object supervision and managed jobs.

Windows process supervision:
- Windows agent shells run inside a Win32 Job Object with
  JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE and without SILENT_BREAKAWAY_OK.
- Spawning detached processes without CREATE_BREAKAWAY_FROM_JOB leaves them
  bound to the shell's Job Object so they are killed when the shell exits.
- `validator_runner`, `repro_runner`, and `adversarial_verifier` previously
  used `proc.kill()` on Windows, leaking grandchild processes and never
  reporting leftover descendants.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import process_runtime
import repro_runner
import validator_runner


def _wait_for_file(path: Path, timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.is_file():
            content = path.read_text(encoding="utf-8").strip()
            if content:
                return content
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {path}")


def _wait_for_job_status(session_dir: Path, job_id: str, wanted: set[str], timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        last = process_runtime.job_status(session_dir, job_id)
        if last.get("status") in wanted:
            return last
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not reach {wanted} within {timeout}s; last={last}")


@unittest.skipUnless(os.name == "nt", "Windows Job Object regression suite")
class WindowsJobObjectTests(unittest.TestCase):
    def test_probe_job_object_returns_typed_limits(self):
        probe = process_runtime.probe_job_object()
        self.assertEqual(probe["platform"], "nt")
        self.assertIsNone(probe["error"], probe)
        self.assertIsInstance(probe["in_job"], bool)
        self.assertIsInstance(probe["kill_on_job_close"], bool)
        self.assertIsInstance(probe["breakaway_ok"], bool)

    def test_detached_without_breakaway_dies_and_breakaway_survives_parent_job_close(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            child_script = (
                "import subprocess, sys, time, pathlib\n"
                "flags = int(sys.argv[1])\n"
                "out = pathlib.Path(sys.argv[2])\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], creationflags=flags)\n"
                "out.write_text(str(p.pid), encoding='utf-8')\n"
                "time.sleep(0.15)\n"
            )
            # 1. Detached WITHOUT breakaway dies when parent KILL_ON_JOB_CLOSE closes.
            m1 = ws / "no_breakaway.pid"
            job1 = process_runtime.create_job_object(kill_on_close=True, breakaway_ok=True)
            try:
                p1 = subprocess.Popen([sys.executable, "-c", child_script, str(0x00000008 | 0x00000200), str(m1)])
                process_runtime.assign_process_to_job(job1, int(p1._handle))
                p1.wait(timeout=10)
                pid1 = int(_wait_for_file(m1))
                self.assertTrue(process_runtime.process_alive_with_start_time(pid1))
            finally:
                process_runtime.close_job_handle(job1)
            time.sleep(0.3)
            self.assertFalse(process_runtime.process_alive_with_start_time(pid1))

            # 2. Detached WITH CREATE_BREAKAWAY_FROM_JOB survives parent job close.
            m2 = ws / "breakaway.pid"
            job2 = process_runtime.create_job_object(kill_on_close=True, breakaway_ok=True)
            pid2 = None
            try:
                p2 = subprocess.Popen(
                    [sys.executable, "-c", child_script, str(0x01000000 | 0x00000008 | 0x00000200), str(m2)]
                )
                process_runtime.assign_process_to_job(job2, int(p2._handle))
                p2.wait(timeout=10)
                pid2 = int(_wait_for_file(m2))
                create_t = process_runtime.get_process_create_time(pid2)
                self.assertTrue(process_runtime.process_alive_with_start_time(pid2, create_t))
            finally:
                process_runtime.close_job_handle(job2)
            time.sleep(0.3)
            try:
                self.assertTrue(process_runtime.process_alive_with_start_time(pid2))
            finally:
                if pid2 is not None:
                    process_runtime.terminate_pid(pid2, 0)

    def test_start_job_detach_fails_closed_when_parent_job_forbids_breakaway(self):
        with tempfile.TemporaryDirectory() as td:
            session_dir = Path(td) / "sess"
            session_dir.mkdir()
            (session_dir / "state.json").write_text(json.dumps({"background_tasks": []}), encoding="utf-8")
            with patch.object(
                process_runtime,
                "probe_job_object",
                return_value={
                    "platform": "nt",
                    "in_job": True,
                    "limit_flags": 0x2000,
                    "kill_on_job_close": True,
                    "breakaway_ok": False,
                    "silent_breakaway_ok": False,
                    "error": None,
                },
            ):
                with self.assertRaises(process_runtime.JobBreakawayDeniedError):
                    process_runtime.start_job(
                        session_dir,
                        [sys.executable, "-c", "pass"],
                        cwd=Path(td),
                        detach=True,
                    )

    def test_run_process_bounded_kills_grandchild_on_timeout_and_detects_leftovers(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            # Timeout kills entire grandchild tree.
            gc_timeout = ws / "gc_timeout.pid"
            code_timeout = (
                "import subprocess, sys, time, pathlib\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                f"pathlib.Path({str(gc_timeout)!r}).write_text(str(p.pid), encoding='utf-8')\n"
                "time.sleep(30)\n"
            )
            rc, _, _, timed_out, _, _ = process_runtime.run_process_bounded(
                [sys.executable, "-c", code_timeout], ws, timeout=1
            )
            self.assertTrue(timed_out)
            self.assertEqual(rc, 124)
            gc_pid = int(_wait_for_file(gc_timeout))
            time.sleep(0.2)
            self.assertFalse(process_runtime.process_alive_with_start_time(gc_pid))

            # Leftover grandchild after parent exits 0 is detected and killed on Windows!
            gc_left = ws / "gc_left.pid"
            code_left = (
                "import subprocess, sys, pathlib\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                f"pathlib.Path({str(gc_left)!r}).write_text(str(p.pid), encoding='utf-8')\n"
            )
            rc2, _, _, timed_out2, _, leftover2 = validator_runner.run_bounded(
                [sys.executable, "-c", code_left], ws, timeout=10
            )
            self.assertFalse(timed_out2)
            self.assertEqual(rc2, 0)
            self.assertTrue(leftover2)
            left_pid = int(_wait_for_file(gc_left))
            time.sleep(0.2)
            self.assertFalse(process_runtime.process_alive_with_start_time(left_pid))

            # repro_runner also kills grandchild tree on timeout.
            gc_repro = ws / "gc_repro.pid"
            code_repro = (
                "import subprocess, sys, time, pathlib\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                f"pathlib.Path({str(gc_repro)!r}).write_text(str(p.pid), encoding='utf-8')\n"
                "time.sleep(30)\n"
            )
            rc3, _, _, timed_out3, _ = repro_runner.run_bounded(
                [sys.executable, "-c", code_repro], ws, timeout=1
            )
            self.assertTrue(timed_out3)
            self.assertEqual(rc3, 124)
            repro_pid = int(_wait_for_file(gc_repro))
            time.sleep(0.2)
            self.assertFalse(process_runtime.process_alive_with_start_time(repro_pid))

    def test_pid_reuse_guard_rejects_mismatched_create_time(self):
        self.assertTrue(process_runtime.process_alive_with_start_time(os.getpid(), process_runtime.get_process_create_time(os.getpid())))
        self.assertFalse(process_runtime.process_alive_with_start_time(os.getpid(), 1))


class ManagedJobLifecycleTests(unittest.TestCase):
    def _make_session(self, root: Path) -> Path:
        session_dir = root / ".gravitas" / "sessions" / "job-session"
        session_dir.mkdir(parents=True)
        (session_dir / "state.json").write_text(json.dumps({"background_tasks": []}), encoding="utf-8")
        return session_dir

    def test_job_completion_logs_exit_code_and_dedup(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            session_dir = self._make_session(ws)
            job_ok = process_runtime.start_job(
                session_dir,
                [sys.executable, "-c", "import sys; print('out-ok'); print('err-ok', file=sys.stderr)"],
                cwd=ws,
                job_key="build-ok",
            )
            done = _wait_for_job_status(session_dir, job_ok["job_id"], {"complete"})
            self.assertEqual(done["exit_code"], 0)
            self.assertIn("out-ok", Path(done["stdout_log"]).read_text(encoding="utf-8"))
            self.assertIn("err-ok", Path(done["stderr_log"]).read_text(encoding="utf-8"))

            # Non-zero exit code recorded honestly.
            job_fail = process_runtime.start_job(
                session_dir,
                [sys.executable, "-c", "import sys; sys.exit(7)"],
                cwd=ws,
                job_key="build-fail",
            )
            failed = _wait_for_job_status(session_dir, job_fail["job_id"], {"failed"})
            self.assertEqual(failed["exit_code"], 7)

            # Re-using job_key after terminal status succeeds; active duplicate is rejected.
            long_job = process_runtime.start_job(
                session_dir,
                [sys.executable, "-c", "import time; time.sleep(30)"],
                cwd=ws,
                job_key="build-ok",
            )
            try:
                with self.assertRaises(process_runtime.DuplicateJobError):
                    process_runtime.start_job(
                        session_dir,
                        [sys.executable, "-c", "import time; time.sleep(30)"],
                        cwd=ws,
                        job_key="build-ok",
                    )
            finally:
                cancelled = process_runtime.cancel_job(session_dir, long_job["job_id"], reason="cleanup")
                self.assertEqual(cancelled["status"], "cancelled")
                # Repeat cancel is idempotent.
                self.assertEqual(process_runtime.cancel_job(session_dir, long_job["job_id"])["status"], "cancelled")
            # Cancelling already-complete job does NOT downgrade it.
            self.assertEqual(process_runtime.cancel_job(session_dir, job_ok["job_id"])["status"], "complete")

    def test_cancellation_timeout_does_not_signal_persisted_pids_or_report_success(self):
        with tempfile.TemporaryDirectory() as td:
            session_dir = self._make_session(Path(td))
            job = session_dir / "jobs" / "job-stale"
            job.mkdir(parents=True)
            meta = {"job_id": job.name, "job_key": "stale", "status": "running", "pid": os.getpid()}
            (job / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
            with patch.object(process_runtime, "terminate_pid") as terminate:
                with self.assertRaisesRegex(TimeoutError, "cancellation pending"):
                    process_runtime.cancel_job(session_dir, job.name, wait_seconds=0)
                terminate.assert_not_called()
            self.assertEqual(process_runtime.job_status(session_dir, job.name)["status"], "running")

    def test_job_timeout_and_crash_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            session_dir = self._make_session(ws)
            tjob = process_runtime.start_job(
                session_dir,
                [sys.executable, "-c", "import time; time.sleep(30)"],
                cwd=ws,
                timeout=1,
            )
            timed_out = _wait_for_job_status(session_dir, tjob["job_id"], {"timed_out"}, timeout=10.0)
            self.assertEqual(timed_out["exit_code"], 124)

            # Simulate abnormal interruption where meta.json says "running" for a dead PID.
            crashed_dir = session_dir / "jobs" / "job-crashed"
            crashed_dir.mkdir(parents=True)
            log_file = crashed_dir / "stdout.log"
            log_file.write_text("partial output before crash\n", encoding="utf-8")
            (crashed_dir / "meta.json").write_text(json.dumps({
                "job_id": "job-crashed",
                "job_key": "crashed-key",
                "session_dir": str(session_dir),
                "command": ["python"],
                "cwd": str(ws),
                "timeout_seconds": 60,
                "status": "running",
                "pid": 999999,
                "process_create_time": 12345,
                "supervisor_pid": 999998,
                "supervisor_create_time": 12345,
                "stdout_log": str(log_file),
                "stderr_log": str(crashed_dir / "stderr.log"),
                "exit_code": None,
            }), encoding="utf-8")
            reconciled = process_runtime.job_status(session_dir, "job-crashed")
            self.assertEqual(reconciled["status"], "terminated")
            self.assertTrue(log_file.is_file())
            self.assertIn("partial output", log_file.read_text(encoding="utf-8"))
            state = json.loads((session_dir / "state.json").read_text(encoding="utf-8"))
            task = next(t for t in state["background_tasks"] if t["id"] == "job-crashed")
            self.assertEqual(task["status"], "terminated")

    def test_cli_job_probe_start_status_cancel(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            session_dir = self._make_session(ws)
            probe = subprocess.run(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "job", "probe"],
                cwd=ws, capture_output=True, text=True, check=False,
            )
            self.assertEqual(probe.returncode, 0, probe.stderr)
            self.assertIn("in_job", json.loads(probe.stdout))

            started = subprocess.run(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "job", "start",
                 "--session-dir", str(session_dir), "--job-key", "cli-test", "--",
                 sys.executable, "-c", "print('cli-job-ok')"],
                cwd=ws, capture_output=True, text=True, check=False,
            )
            self.assertEqual(started.returncode, 0, started.stderr or started.stdout)
            job_id = json.loads(started.stdout)["job_id"]
            done = _wait_for_job_status(session_dir, job_id, {"complete"})
            self.assertIn("cli-job-ok", Path(done["stdout_log"]).read_text(encoding="utf-8"))

            # Verify CLI job status, cancel, --cwd confinement, invalid job_id, and probe-error fail-closed.
            st = subprocess.run(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "job", "status",
                 "--session-dir", str(session_dir), "--job-id", job_id],
                cwd=ws, capture_output=True, text=True, check=False,
            )
            self.assertEqual(st.returncode, 0, st.stderr or st.stdout)
            self.assertEqual(json.loads(st.stdout)["status"], "complete")

            escape = subprocess.run(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "job", "start",
                 "--session-dir", str(session_dir), "--cwd", str(ws.parent), "--",
                 sys.executable, "-c", "pass"],
                cwd=ws, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(escape.returncode, 0)

            bad_id = subprocess.run(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "job", "cancel",
                 "--session-dir", str(session_dir), "--job-id", ".."],
                cwd=ws, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(bad_id.returncode, 0)

            # Start a sleeping job and cancel it via CLI.
            sleeping = subprocess.run(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "job", "start",
                 "--session-dir", str(session_dir), "--job-key", "cli-cancel", "--",
                 sys.executable, "-c", "import time; time.sleep(30)"],
                cwd=ws, capture_output=True, text=True, check=False,
            )
            self.assertEqual(sleeping.returncode, 0, sleeping.stderr or sleeping.stdout)
            sleep_id = json.loads(sleeping.stdout)["job_id"]
            cancelled = subprocess.run(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "job", "cancel",
                 "--session-dir", str(session_dir), "--job-id", sleep_id],
                cwd=ws, capture_output=True, text=True, check=False,
            )
            self.assertEqual(cancelled.returncode, 0, cancelled.stderr or cancelled.stdout)
            self.assertEqual(json.loads(cancelled.stdout)["status"], "cancelled")

    def test_start_job_detach_fails_closed_when_probe_errors(self):
        if os.name != "nt":
            self.skipTest("Windows-only Job Object probe")
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            session_dir = self._make_session(ws)
            with patch.object(
                process_runtime,
                "probe_job_object",
                return_value={
                    "platform": "nt",
                    "in_job": None,
                    "limit_flags": None,
                    "kill_on_job_close": None,
                    "breakaway_ok": None,
                    "silent_breakaway_ok": None,
                    "error": "IsProcessInJob failed (WinError 5)",
                },
            ):
                with self.assertRaises(process_runtime.JobBreakawayDeniedError):
                    process_runtime.start_job(
                        session_dir, [sys.executable, "-c", "pass"], cwd=ws, detach=True
                    )


if __name__ == "__main__":
    unittest.main()
