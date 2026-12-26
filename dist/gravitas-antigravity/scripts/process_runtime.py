#!/usr/bin/env python3
"""Cross-platform process-tree supervision and durable managed jobs.

On Windows, agent shells commonly execute inside a Win32 Job Object configured
with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` (and without
``SILENT_BREAKAWAY_OK``). Spawning a child with ``DETACHED_PROCESS`` or
``CREATE_NEW_PROCESS_GROUP`` alone keeps the child inside the shell's Job
Object, so Windows terminates it when the shell exits. Meanwhile, calling
``proc.kill()`` on timeout only terminates the direct PID and leaves
grandchild processes alive.

This module provides:
1. 64-bit-safe Win32 Job Object inspection, assignment, accounting, and
   process-tree termination (no external dependencies).
2. ``run_process_bounded``: bounded execution that kills the entire process
   tree on timeout/exception and detects leftover descendant processes on both
   POSIX (process groups) and Windows (Job Objects).
3. Durable managed background jobs under ``<session_dir>/jobs/<job_id>/`` with
   persistent stdout/stderr logs, exit-code tracking, explicit breakaway
   probing (fail-closed when breakaway is disallowed), PID-creation-time
   identity checks against PID reuse, duplicate-job prevention, cancellation,
   and interruption recovery.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import IO, Any

from evidence_chain import atomic_write_text, file_lock, read_text_retry

DEFAULT_OUTPUT_CAP = 1_000_000
DEFAULT_JOB_TIMEOUT = 3600
MAX_JOB_TIMEOUT = 86400
_JOB_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
TERMINAL_JOB_STATUSES = frozenset({"complete", "failed", "cancelled", "timed_out", "terminated"})

# Win32 constants
_JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
_JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x00001000
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

_PROCESS_TERMINATE = 0x0001
_SYNCHRONIZE = 0x00100000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WAIT_TIMEOUT = 0x00000102

_CREATE_NEW_PROCESS_GROUP = 0x00000200
_DETACHED_PROCESS = 0x00000008
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000


class DuplicateJobError(ValueError):
    """An active managed job with the same dedup key already exists."""

    def __init__(self, message: str, *, existing_job: dict[str, Any]):
        super().__init__(message)
        self.existing_job = existing_job


class JobBreakawayDeniedError(OSError):
    """Parent Windows Job Object forbids explicit breakaway for detached jobs."""


@lru_cache(maxsize=1)
def _win32_kernel32():
    """Return a cached kernel32 handle with explicit 64-bit-safe signatures."""
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.argtypes = []
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    k.IsProcessInJob.restype = wintypes.BOOL
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.SetInformationJobObject.restype = wintypes.BOOL
    k.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    k.QueryInformationJobObject.restype = wintypes.BOOL
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.AssignProcessToJobObject.restype = wintypes.BOOL
    k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.TerminateJobObject.restype = wintypes.BOOL
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    k.GetProcessTimes.restype = wintypes.BOOL
    k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.TerminateProcess.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    return k


def _make_win32_job_structs():
    from ctypes import wintypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("TotalUserTime", ctypes.c_int64),
            ("TotalKernelTime", ctypes.c_int64),
            ("ThisPeriodTotalUserTime", ctypes.c_int64),
            ("ThisPeriodTotalKernelTime", ctypes.c_int64),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        ]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_uint64)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    return FILETIME, JOBOBJECT_BASIC_ACCOUNTING_INFORMATION, JOBOBJECT_EXTENDED_LIMIT_INFORMATION


def probe_job_object() -> dict[str, Any]:
    """Inspect the current process's Windows Job Object limits (POSIX-safe)."""
    if os.name != "nt":
        return {
            "platform": os.name,
            "in_job": False,
            "limit_flags": 0,
            "kill_on_job_close": False,
            "breakaway_ok": False,
            "silent_breakaway_ok": False,
            "error": None,
        }
    from ctypes import wintypes

    k = _win32_kernel32()
    _, _, ext_cls = _make_win32_job_structs()
    in_job = wintypes.BOOL(False)
    if not k.IsProcessInJob(k.GetCurrentProcess(), None, ctypes.byref(in_job)):
        err = ctypes.get_last_error()
        return {
            "platform": "nt",
            "in_job": None,
            "limit_flags": None,
            "kill_on_job_close": None,
            "breakaway_ok": None,
            "silent_breakaway_ok": None,
            "error": f"IsProcessInJob failed (WinError {err})",
        }
    if not in_job.value:
        return {
            "platform": "nt",
            "in_job": False,
            "limit_flags": 0,
            "kill_on_job_close": False,
            "breakaway_ok": True,
            "silent_breakaway_ok": False,
            "error": None,
        }
    info = ext_cls()
    returned = wintypes.DWORD(0)
    if not k.QueryInformationJobObject(
        None, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(returned)
    ):
        err = ctypes.get_last_error()
        return {
            "platform": "nt",
            "in_job": True,
            "limit_flags": None,
            "kill_on_job_close": None,
            "breakaway_ok": False,
            "silent_breakaway_ok": False,
            "error": f"QueryInformationJobObject failed (WinError {err})",
        }
    flags = int(info.BasicLimitInformation.LimitFlags)
    return {
        "platform": "nt",
        "in_job": True,
        "limit_flags": flags,
        "kill_on_job_close": bool(flags & _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE),
        "breakaway_ok": bool(flags & _JOB_OBJECT_LIMIT_BREAKAWAY_OK),
        "silent_breakaway_ok": bool(flags & _JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK),
        "error": None,
    }


def create_job_object(*, kill_on_close: bool = True, breakaway_ok: bool = False) -> int:
    """Create a dedicated Windows Job Object and configure its limit flags."""
    if os.name != "nt":
        raise OSError("Windows Job Objects are only available on Windows")
    k = _win32_kernel32()
    _, _, ext_cls = _make_win32_job_structs()
    handle = k.CreateJobObjectW(None, None)
    if not handle:
        err = ctypes.get_last_error()
        raise OSError(err, f"CreateJobObjectW failed (WinError {err})")
    flags = 0
    if kill_on_close:
        flags |= _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if breakaway_ok:
        flags |= _JOB_OBJECT_LIMIT_BREAKAWAY_OK
    info = ext_cls()
    info.BasicLimitInformation.LimitFlags = flags
    if not k.SetInformationJobObject(
        handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
    ):
        err = ctypes.get_last_error()
        k.CloseHandle(handle)
        raise OSError(err, f"SetInformationJobObject failed (WinError {err})")
    return int(handle)


def assign_process_to_job(job_handle: int, proc_handle: int) -> None:
    """Assign a process handle to a Windows Job Object."""
    k = _win32_kernel32()
    if not k.AssignProcessToJobObject(job_handle, proc_handle):
        err = ctypes.get_last_error()
        raise OSError(err, f"AssignProcessToJobObject failed (WinError {err})")


def job_active_process_count(job_handle: int) -> int | None:
    """Return active process count in a Windows Job Object, or None on error."""
    if os.name != "nt" or not job_handle:
        return None
    from ctypes import wintypes

    k = _win32_kernel32()
    _, acct_cls, _ = _make_win32_job_structs()
    acct = acct_cls()
    returned = wintypes.DWORD(0)
    if not k.QueryInformationJobObject(
        job_handle, _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION, ctypes.byref(acct), ctypes.sizeof(acct), ctypes.byref(returned)
    ):
        return None
    return int(acct.ActiveProcesses)


def terminate_job(job_handle: int, exit_code: int = 124) -> bool:
    if os.name != "nt" or not job_handle:
        return False
    k = _win32_kernel32()
    return bool(k.TerminateJobObject(job_handle, int(exit_code)))


def close_job_handle(job_handle: int | None) -> None:
    if os.name == "nt" and job_handle:
        _win32_kernel32().CloseHandle(job_handle)


def get_process_create_time(pid: int) -> int | None:
    """Return a stable OS process start-time token to detect PID reuse."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    if os.name == "nt":
        k = _win32_kernel32()
        ft_cls, _, _ = _make_win32_job_structs()
        handle = k.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            created, exited, kernel, user = ft_cls(), ft_cls(), ft_cls(), ft_cls()
            if not k.GetProcessTimes(
                handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return None
            return (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)
        finally:
            k.CloseHandle(handle)
    return None


def process_alive_with_start_time(pid: int | None, expected_create_time: int | None = None) -> bool:
    """True only when ``pid`` is alive AND (when known) matches its start time."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        k = _win32_kernel32()
        handle = k.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE, False, pid)
        if not handle:
            return False
        try:
            if k.WaitForSingleObject(handle, 0) != _WAIT_TIMEOUT:
                return False
            if expected_create_time is not None:
                ft_cls, _, _ = _make_win32_job_structs()
                created, exited, kernel, user = ft_cls(), ft_cls(), ft_cls(), ft_cls()
                if not k.GetProcessTimes(
                    handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
                ):
                    return False
                actual = (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)
                if actual != expected_create_time:
                    return False
            return True
        finally:
            k.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def terminate_pid(pid: int, exit_code: int = 124, *, expected_create_time: int | None = None) -> bool:
    """Terminate a process safely after checking PID start-time identity."""
    if not process_alive_with_start_time(pid, expected_create_time):
        return False
    if os.name == "nt":
        k = _win32_kernel32()
        handle = k.OpenProcess(_PROCESS_TERMINATE | _PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            if expected_create_time is not None:
                ft_cls, _, _ = _make_win32_job_structs()
                created, exited, kernel, user = ft_cls(), ft_cls(), ft_cls(), ft_cls()
                if not k.GetProcessTimes(
                    handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
                ):
                    return False
                actual = (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)
                if actual != expected_create_time:
                    return False
            return bool(k.TerminateProcess(handle, int(exit_code)))
        finally:
            k.CloseHandle(handle)
    try:
        os.killpg(pid, signal.SIGKILL)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
            return True
        except OSError:
            return False


def _read_capped(handle: IO[bytes], output_cap: int) -> bytes:
    handle.seek(0)
    return handle.read(output_cap + 1)[:output_cap]


def run_process_bounded(
    command: list[str],
    cwd: Path,
    timeout: int,
    *,
    env: dict[str, str] | None = None,
    stdout_file: IO[bytes] | None = None,
    stderr_file: IO[bytes] | None = None,
    output_cap: int = DEFAULT_OUTPUT_CAP,
) -> tuple[int, bytes, bytes, bool, int, bool]:
    """Execute ``command`` under process-tree supervision and return execution tuple.

    Returns ``(returncode, stdout_bytes, stderr_bytes, timed_out, elapsed_ms, leftover_processes)``.
    On Windows, assigns the child to a dedicated Job Object with
    ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` so timeout/exception kills the entire
    descendant tree and ``ActiveProcesses`` detects leftover grandchildren.
    """
    start = time.monotonic()
    job_handle: int | None = None
    with ExitStack() as stack:
        out_f: IO[bytes] = stack.enter_context(tempfile.TemporaryFile()) if stdout_file is None else stdout_file
        err_f: IO[bytes] = stack.enter_context(tempfile.TemporaryFile()) if stderr_file is None else stderr_file
        try:
            popen_kwargs: dict[str, Any] = {
                "cwd": cwd,
                "stdout": out_f,
                "stderr": err_f,
                "shell": False,
            }
            if env is not None:
                popen_kwargs["env"] = env
            if os.name == "posix":
                popen_kwargs["start_new_session"] = True
            elif os.name == "nt":
                popen_kwargs["creationflags"] = _CREATE_NEW_PROCESS_GROUP
                try:
                    job_handle = create_job_object(kill_on_close=True)
                except OSError:
                    job_handle = None

            proc = subprocess.Popen(command, **popen_kwargs)
            if os.name == "nt" and job_handle is not None:
                try:
                    assign_process_to_job(job_handle, int(proc._handle))
                except OSError:
                    close_job_handle(job_handle)
                    job_handle = None

            def kill_tree() -> None:
                if os.name == "posix":
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                elif os.name == "nt" and job_handle is not None:
                    terminate_job(job_handle, 124)
                elif proc.poll() is None:
                    proc.kill()

            try:
                rc = proc.wait(timeout=timeout)
                timed_out = False
            except subprocess.TimeoutExpired:
                kill_tree()
                proc.wait()
                rc = 124
                timed_out = True
            except BaseException:
                kill_tree()
                proc.wait()
                raise

            leftover_processes = False
            if not timed_out:
                if os.name == "posix":
                    try:
                        os.killpg(proc.pid, 0)
                    except ProcessLookupError:
                        pass
                    else:
                        kill_tree()
                        leftover_processes = True
                elif os.name == "nt" and job_handle is not None:
                    active = job_active_process_count(job_handle)
                    if active is not None and active > 0:
                        kill_tree()
                        leftover_processes = True

            elapsed_ms = round((time.monotonic() - start) * 1000)
            out_f.flush()
            err_f.flush()
            out_b = _read_capped(out_f, output_cap)
            err_b = _read_capped(err_f, output_cap)
            return rc, out_b, err_b, timed_out, elapsed_ms, leftover_processes
        finally:
            close_job_handle(job_handle)


# ---------------------------------------------------------------------------
# Durable managed jobs (persistent logs, dedup, breakaway, crash recovery)
# ---------------------------------------------------------------------------

def _jobs_root(session_dir: Path) -> Path:
    return session_dir / "jobs"


def _job_dir(session_dir: Path, job_id: str) -> Path:
    if (
        not isinstance(job_id, str)
        or job_id in (".", "..")
        or not _JOB_ID_PATTERN.fullmatch(job_id)
    ):
        raise ValueError(f"invalid job_id {job_id!r}")
    root = _jobs_root(session_dir).resolve()
    candidate = (_jobs_root(session_dir) / job_id).resolve()
    if candidate.parent != root:
        raise ValueError(f"job_id escapes jobs directory: {job_id!r}")
    return candidate


def _load_job_meta(job_dir: Path) -> dict[str, Any]:
    return json.loads(read_text_retry(job_dir / "meta.json", encoding="utf-8"))


def _save_job_meta(job_dir: Path, meta: dict[str, Any]) -> None:
    atomic_write_text(job_dir / "meta.json", json.dumps(meta, indent=2), fsync=False)


def _sync_session_background_task(session_dir: Path, meta: dict[str, Any]) -> None:
    """Mirror managed job status into ``state.json['background_tasks']``."""
    state_path = session_dir / "state.json"
    if not state_path.is_file():
        return
    with file_lock(session_dir / ".state.lock"):
        try:
            state = json.loads(read_text_retry(state_path, encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(state, dict):
            return
        tasks = state.get("background_tasks")
        if not isinstance(tasks, list):
            tasks = []
            state["background_tasks"] = tasks
        entry = {
            "id": meta["job_id"],
            "job_key": meta["job_key"],
            "status": "running" if meta["status"] in ("starting", "running") else meta["status"],
            "pid": meta.get("pid"),
            "exit_code": meta.get("exit_code"),
            "stdout_log": meta.get("stdout_log"),
            "stderr_log": meta.get("stderr_log"),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        for idx, existing in enumerate(tasks):
            if isinstance(existing, dict) and existing.get("id") == meta["job_id"]:
                tasks[idx] = entry
                break
        else:
            tasks.append(entry)
        atomic_write_text(state_path, json.dumps(state, indent=2), fsync=False)


def _default_job_key(command: list[str], cwd: Path) -> str:
    payload = json.dumps({"command": command, "cwd": str(cwd.resolve())}, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


@contextmanager
def _jobs_lock(session_dir: Path):
    _jobs_root(session_dir).mkdir(parents=True, exist_ok=True)
    with file_lock(session_dir / ".jobs.lock"):
        yield


def _reconcile_job_unlocked(session_dir: Path, job_dir: Path) -> dict[str, Any] | None:
    meta_path = job_dir / "meta.json"
    if not meta_path.is_file():
        return None
    try:
        meta = _load_job_meta(job_dir)
    except (OSError, ValueError):
        return None
    if meta.get("status") in TERMINAL_JOB_STATUSES:
        return meta
    sup_alive = process_alive_with_start_time(meta.get("supervisor_pid"), meta.get("supervisor_create_time"))
    tgt_alive = process_alive_with_start_time(meta.get("pid"), meta.get("process_create_time"))
    if not sup_alive and not tgt_alive:
        meta["status"] = "terminated"
        meta["finished_at"] = datetime.now(timezone.utc).isoformat()
        meta["terminal_reason"] = "process exited abnormally or was terminated externally"
        _save_job_meta(job_dir, meta)
        _sync_session_background_task(session_dir, meta)
    return meta


def reconcile_jobs(session_dir: Path) -> list[dict[str, Any]]:
    """Reconcile all persisted managed jobs after crash or interruption."""
    root = _jobs_root(session_dir)
    if not root.is_dir():
        return []
    results: list[dict[str, Any]] = []
    with _jobs_lock(session_dir):
        for entry in sorted(root.iterdir()):
            if not entry.is_dir():
                continue
            meta = _reconcile_job_unlocked(session_dir, entry)
            if meta is not None:
                results.append(meta)
    return results


def job_status(session_dir: Path, job_id: str | None = None) -> dict[str, Any] | list[dict[str, Any]]:
    """Return reconciled status for one job or all jobs in ``session_dir``."""
    jobs = reconcile_jobs(session_dir)
    if job_id is None:
        return jobs
    for job in jobs:
        if job.get("job_id") == job_id:
            return job
    raise ValueError(f"unknown job_id {job_id!r}")


def start_job(
    session_dir: Path,
    command: list[str],
    *,
    cwd: Path,
    timeout: int = DEFAULT_JOB_TIMEOUT,
    job_key: str | None = None,
    detach: bool = False,
) -> dict[str, Any]:
    """Launch a supervised background job with persistent logs and dedup guard."""
    if not isinstance(command, list) or not command or any(not isinstance(p, str) or not p for p in command):
        raise ValueError("command must be a non-empty list of non-empty strings")
    if type(timeout) is not int or not 1 <= timeout <= MAX_JOB_TIMEOUT:
        raise ValueError(f"timeout must be an integer between 1 and {MAX_JOB_TIMEOUT}")
    cwd = Path(cwd).resolve()
    if not cwd.is_dir():
        raise ValueError(f"cwd is not a directory: {cwd}")
    key = job_key.strip() if isinstance(job_key, str) and job_key.strip() else _default_job_key(command, cwd)
    job_probe = probe_job_object()

    creationflags = 0
    breakaway_used = False
    if os.name == "nt":
        creationflags = _CREATE_NEW_PROCESS_GROUP
        if detach:
            creationflags |= _DETACHED_PROCESS
            if (
                job_probe.get("error")
                or job_probe.get("in_job") is None
                or (job_probe.get("in_job") and job_probe.get("kill_on_job_close") is None)
            ):
                raise JobBreakawayDeniedError(
                    "Cannot launch detached Windows job: failed to inspect parent Job Object "
                    f"({job_probe.get('error') or 'unknown state'}). Run synchronously or verify host job policy."
                )
            if job_probe.get("in_job") and job_probe.get("kill_on_job_close"):
                if not job_probe.get("breakaway_ok"):
                    raise JobBreakawayDeniedError(
                        "Cannot launch detached Windows job: parent Job Object has "
                        "JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE without JOB_OBJECT_LIMIT_BREAKAWAY_OK "
                        f"(limit_flags={job_probe.get('limit_flags')}). Run synchronously or from a host "
                        "that permits breakaway."
                    )
                creationflags |= _CREATE_BREAKAWAY_FROM_JOB
                breakaway_used = True

    with _jobs_lock(session_dir):
        root = _jobs_root(session_dir)
        root.mkdir(parents=True, exist_ok=True)
        for existing_dir in sorted(root.iterdir()):
            if not existing_dir.is_dir():
                continue
            existing = _reconcile_job_unlocked(session_dir, existing_dir)
            if (
                existing is not None
                and existing.get("job_key") == key
                and existing.get("status") not in TERMINAL_JOB_STATUSES
            ):
                raise DuplicateJobError(
                    f"active job {existing['job_id']!r} already running for key {key!r}",
                    existing_job=existing,
                )

        job_id = f"job-{uuid.uuid4().hex[:12]}"
        jdir = _job_dir(session_dir, job_id)
        jdir.mkdir(parents=True, exist_ok=False)
        stdout_log = jdir / "stdout.log"
        stderr_log = jdir / "stderr.log"
        stdout_log.touch()
        stderr_log.touch()
        meta: dict[str, Any] = {
            "job_id": job_id,
            "job_key": key,
            "session_dir": str(session_dir.resolve()),
            "command": list(command),
            "cwd": str(cwd),
            "timeout_seconds": timeout,
            "status": "starting",
            "detach": detach,
            "breakaway_used": breakaway_used,
            "parent_job_flags": job_probe.get("limit_flags"),
            "stdout_log": str(stdout_log.resolve()),
            "stderr_log": str(stderr_log.resolve()),
            "pid": None,
            "process_create_time": None,
            "supervisor_pid": None,
            "supervisor_create_time": None,
            "exit_code": None,
            "timed_out": False,
            "cancelled": False,
            "leftover_processes": False,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "finished_at": None,
            "terminal_reason": None,
        }
        _save_job_meta(jdir, meta)

        sup_cmd = [sys.executable, str(Path(__file__).resolve()), "_supervise", "--job-dir", str(jdir.resolve())]
        sup_kwargs: dict[str, Any] = {
            "cwd": cwd,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
        }
        if os.name == "nt":
            sup_kwargs["creationflags"] = creationflags
        elif os.name == "posix":
            sup_kwargs["start_new_session"] = True
        try:
            sup = subprocess.Popen(sup_cmd, **sup_kwargs)
        except OSError as error:
            meta["status"] = "failed"
            meta["finished_at"] = datetime.now(timezone.utc).isoformat()
            meta["terminal_reason"] = f"supervisor spawn failed: {error}"
            _save_job_meta(jdir, meta)
            _sync_session_background_task(session_dir, meta)
            raise
        sup_pid = sup.pid
        sup_create = get_process_create_time(sup_pid)
        current = _load_job_meta(jdir)
        if current.get("status") == "starting":
            current["supervisor_pid"] = sup_pid
            current["supervisor_create_time"] = sup_create
            _save_job_meta(jdir, current)
            _sync_session_background_task(session_dir, current)
        return current


def cancel_job(session_dir: Path, job_id: str, *, reason: str = "cancelled by user", wait_seconds: float = 3.0) -> dict[str, Any]:
    """Request cancellation of a managed job; idempotent on terminal jobs."""
    jdir = _job_dir(session_dir, job_id)
    if not (jdir / "meta.json").is_file():
        raise ValueError(f"unknown job_id {job_id!r}")
    meta = _load_job_meta(jdir)
    if meta.get("status") in TERMINAL_JOB_STATUSES:
        return meta
    atomic_write_text(jdir / "cancel.flag", reason, fsync=False)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        meta = _load_job_meta(jdir)
        if meta.get("status") in TERMINAL_JOB_STATUSES:
            return meta
        time.sleep(0.05)
    # Fallback force kill when supervisor did not finish within grace period.
    tgt_pid = meta.get("pid")
    if isinstance(tgt_pid, int):
        terminate_pid(tgt_pid, 130, expected_create_time=meta.get("process_create_time"))
    sup_pid = meta.get("supervisor_pid")
    if isinstance(sup_pid, int):
        terminate_pid(sup_pid, 130, expected_create_time=meta.get("supervisor_create_time"))
    with _jobs_lock(session_dir):
        meta = _load_job_meta(jdir)
        if meta.get("status") not in TERMINAL_JOB_STATUSES:
            meta["status"] = "cancelled"
            meta["cancelled"] = True
            meta["exit_code"] = 130
            meta["finished_at"] = datetime.now(timezone.utc).isoformat()
            meta["terminal_reason"] = reason
            _save_job_meta(jdir, meta)
            _sync_session_background_task(session_dir, meta)
    return meta


def _supervise(job_dir: Path) -> int:
    meta = _load_job_meta(job_dir)
    session_dir = Path(meta["session_dir"])
    command = meta["command"]
    cwd = Path(meta["cwd"])
    timeout = int(meta["timeout_seconds"])
    cancel_flag = job_dir / "cancel.flag"
    stdout_log = Path(meta["stdout_log"])
    stderr_log = Path(meta["stderr_log"])
    job_handle: int | None = None
    start = time.monotonic()

    def _update_meta(updater) -> dict[str, Any]:
        with _jobs_lock(session_dir):
            current = _load_job_meta(job_dir)
            updated = updater(current)
            _save_job_meta(job_dir, updated)
            _sync_session_background_task(session_dir, updated)
            return updated

    with stdout_log.open("ab") as out_f, stderr_log.open("ab") as err_f:
        popen_kwargs: dict[str, Any] = {
            "cwd": cwd,
            "stdin": subprocess.DEVNULL,
            "stdout": out_f,
            "stderr": err_f,
            "shell": False,
        }
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True
        elif os.name == "nt":
            popen_kwargs["creationflags"] = _CREATE_NEW_PROCESS_GROUP
            try:
                job_handle = create_job_object(kill_on_close=True)
            except OSError:
                job_handle = None
        try:
            proc = subprocess.Popen(command, **popen_kwargs)
        except OSError as error:
            close_job_handle(job_handle)
            def _mark_spawn_failed(current: dict[str, Any]) -> dict[str, Any]:
                if current.get("status") not in TERMINAL_JOB_STATUSES:
                    current["status"] = "failed"
                    current["exit_code"] = 127
                    current["finished_at"] = datetime.now(timezone.utc).isoformat()
                    current["terminal_reason"] = f"command spawn failed: {error}"
                return current
            _update_meta(_mark_spawn_failed)
            return 127

        try:
            if os.name == "nt" and job_handle is not None:
                try:
                    assign_process_to_job(job_handle, int(proc._handle))
                except OSError:
                    close_job_handle(job_handle)
                    job_handle = None

            def _mark_running(current: dict[str, Any]) -> dict[str, Any]:
                if current.get("status") not in TERMINAL_JOB_STATUSES:
                    current["status"] = "running"
                    current["pid"] = proc.pid
                    current["process_create_time"] = get_process_create_time(proc.pid)
                    current["supervisor_pid"] = os.getpid()
                    current["supervisor_create_time"] = get_process_create_time(os.getpid())
                return current
            _update_meta(_mark_running)

            def kill_tree(code: int) -> None:
                if os.name == "posix":
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                elif os.name == "nt" and job_handle is not None:
                    terminate_job(job_handle, code)
                elif proc.poll() is None:
                    proc.kill()

            cancelled = False
            timed_out = False
            cancel_reason = ""
            teardown_incomplete = False
            while proc.poll() is None:
                if cancel_flag.exists():
                    cancelled = True
                    try:
                        cancel_reason = cancel_flag.read_text(encoding="utf-8").strip()
                    except OSError:
                        cancel_reason = "cancelled"
                    kill_tree(130)
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        teardown_incomplete = True
                    break
                if time.monotonic() - start >= timeout:
                    timed_out = True
                    kill_tree(124)
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        teardown_incomplete = True
                    break
                time.sleep(0.05)

            leftover = False
            if not cancelled and not timed_out:
                if os.name == "nt" and job_handle is not None:
                    active = job_active_process_count(job_handle)
                    if active is not None and active > 0:
                        kill_tree(proc.returncode or 0)
                        leftover = True
                elif os.name == "posix":
                    try:
                        os.killpg(proc.pid, 0)
                    except ProcessLookupError:
                        pass
                    else:
                        kill_tree(proc.returncode or 0)
                        leftover = True

            rc = proc.returncode if proc.returncode is not None else -1
            if cancelled:
                status = "cancelled"
                rc = 130
                reason = cancel_reason or "cancelled"
                if teardown_incomplete:
                    reason += " (teardown timed out after 5s)"
            elif timed_out:
                status = "timed_out"
                rc = 124
                reason = f"exceeded timeout of {timeout}s"
                if teardown_incomplete:
                    reason += " (teardown timed out after 5s)"
            elif rc == 0:
                status = "complete"
                reason = "completed normally" + (" (leftover descendants terminated)" if leftover else "")
            else:
                status = "failed"
                reason = f"exited with code {rc}"

            def _mark_done(current: dict[str, Any]) -> dict[str, Any]:
                if current.get("status") not in TERMINAL_JOB_STATUSES:
                    current["status"] = status
                    current["exit_code"] = rc
                    current["cancelled"] = cancelled
                    current["timed_out"] = timed_out
                    current["leftover_processes"] = leftover
                    current["teardown_incomplete"] = teardown_incomplete
                    current["finished_at"] = datetime.now(timezone.utc).isoformat()
                    current["terminal_reason"] = reason
                return current
            _update_meta(_mark_done)
            return rc
        finally:
            close_job_handle(job_handle)


def main() -> int:
    parser = argparse.ArgumentParser(description="Gravitas process runtime helper")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sup = sub.add_parser("_supervise")
    sup.add_argument("--job-dir", required=True)
    args = parser.parse_args()
    if args.cmd == "_supervise":
        return _supervise(Path(args.job_dir))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
