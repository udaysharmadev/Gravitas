"""Append-only, hash-linked evidence records with user-local head anchors.

Anchors detect project-ledger rewrites only while the per-user anchor directory
remains outside the attacker-controlled write scope; they do not authenticate
against a same-user process that can rewrite both locations.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import errno
import threading
import time
from typing import Any
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8", errors="surrogatepass")).hexdigest()


def native_operation_id(conversation: str, step: object, tool: str, args: dict) -> str | None:
    """Identify a native call without retaining its potentially sensitive arguments."""
    if not conversation or type(step) is not int or step < 0:
        return None
    return sha256({"conversation": conversation, "step": step, "tool": tool, "args": args})


# Compatibility for callers that used the earlier file-only helper.
native_file_operation_id = native_operation_id


def file_sha256(path: Path) -> str | None:
    """Hash a readable regular file; unavailable hashes never satisfy read guards."""
    try:
        if not path.is_file():
            return None
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(131072), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _session_key(session_dir: Path) -> str:
    return hashlib.sha256(str(session_dir.resolve()).encode("utf-8")).hexdigest()


DEFAULT_LOCK_TIMEOUT = 5.0
DEFAULT_REPLACE_TIMEOUT = 2.0
DEFAULT_READ_RETRY_TIMEOUT = 0.5
_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[Path, threading.Lock] = {}


class LockAcquisitionError(TimeoutError):
    """Raised when a cross-process lock cannot be acquired within its deadline."""

    def __init__(
        self,
        message: str,
        *,
        lock_path: Path | None = None,
        timeout: float | None = None,
        last_error: int | None = None,
    ) -> None:
        super().__init__(message)
        self.lock_path = lock_path
        self.timeout = timeout
        self.last_error = last_error


def _default_lock_timeout(timeout: float | None) -> float:
    if timeout is not None:
        return max(0.0, float(timeout))
    raw = os.environ.get("GRAVITAS_LOCK_TIMEOUT")
    if raw is not None:
        try:
            parsed = float(raw)
        except ValueError:
            parsed = -1.0
        if parsed > 0:
            return parsed
    return DEFAULT_LOCK_TIMEOUT


def _is_transient_windows_sharing_error(error: OSError) -> bool:
    winerror = getattr(error, "winerror", None)
    if winerror in (5, 32, 33):
        return True
    return os.name == "nt" and error.errno in (errno.EACCES, errno.EAGAIN)


def _sleep_backoff(delay: float, deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return delay
    time.sleep(min(delay, remaining))
    return min(delay * 2.0, 0.05)


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_void_p),
            ("InternalHigh", ctypes.c_void_p),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = wintypes.HANDLE

    _kernel32.LockFileEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_OVERLAPPED),
    ]
    _kernel32.LockFileEx.restype = wintypes.BOOL

    _kernel32.UnlockFileEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_OVERLAPPED),
    ]
    _kernel32.UnlockFileEx.restype = wintypes.BOOL

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    _GENERIC_READ = 0x80000000
    _GENERIC_WRITE = 0x40000000
    _FILE_SHARE_READ = 0x00000001
    _FILE_SHARE_WRITE = 0x00000002
    _FILE_SHARE_DELETE = 0x00000004
    _OPEN_EXISTING = 3
    _OPEN_ALWAYS = 4
    _FILE_ATTRIBUTE_NORMAL = 0x00000080
    _LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
    _LOCKFILE_EXCLUSIVE_LOCK = 0x00000002
    _ERROR_ACCESS_DENIED = 5
    _ERROR_SHARING_VIOLATION = 32
    _ERROR_LOCK_VIOLATION = 33
    _ERROR_IO_PENDING = 997
    _SHARE_ALL = _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE


def _acquire_windows_file_lock(
    lock_path: Path, deadline: float, timeout: float
) -> tuple[int, Any]:
    """Open lock_path with full sharing and lock byte range [0, 1) via LockFileEx."""
    delay = 0.005
    handle = _INVALID_HANDLE_VALUE
    path_str = str(lock_path)
    while True:
        handle = _kernel32.CreateFileW(
            path_str,
            _GENERIC_READ | _GENERIC_WRITE,
            _SHARE_ALL,
            None,
            _OPEN_ALWAYS,
            _FILE_ATTRIBUTE_NORMAL,
            None,
        )
        if handle == _INVALID_HANDLE_VALUE:
            win_err = ctypes.get_last_error()
            if win_err in (_ERROR_SHARING_VIOLATION, _ERROR_ACCESS_DENIED) and lock_path.exists():
                handle = _kernel32.CreateFileW(
                    path_str,
                    _GENERIC_READ,
                    _SHARE_ALL,
                    None,
                    _OPEN_EXISTING,
                    _FILE_ATTRIBUTE_NORMAL,
                    None,
                )
            if handle == _INVALID_HANDLE_VALUE:
                win_err_final = ctypes.get_last_error() if win_err in (_ERROR_SHARING_VIOLATION, _ERROR_ACCESS_DENIED) else win_err
                if win_err in (_ERROR_SHARING_VIOLATION, _ERROR_ACCESS_DENIED) and time.monotonic() < deadline:
                    delay = _sleep_backoff(delay, deadline)
                    continue
                if win_err in (_ERROR_SHARING_VIOLATION, _ERROR_ACCESS_DENIED):
                    raise LockAcquisitionError(
                        f"timed out after {timeout:.2f}s opening lock {lock_path} (WinError {win_err_final})",
                        lock_path=lock_path,
                        timeout=timeout,
                        last_error=win_err_final,
                    )
                raise ctypes.WinError(win_err)
        break

    ov = _OVERLAPPED()
    delay = 0.005
    try:
        while True:
            ok = _kernel32.LockFileEx(
                handle,
                _LOCKFILE_EXCLUSIVE_LOCK | _LOCKFILE_FAIL_IMMEDIATELY,
                0,
                1,
                0,
                ctypes.byref(ov),
            )
            if ok:
                return handle, ov
            win_err = ctypes.get_last_error()
            if win_err in (
                _ERROR_LOCK_VIOLATION,
                _ERROR_IO_PENDING,
                _ERROR_SHARING_VIOLATION,
                _ERROR_ACCESS_DENIED,
            ):
                if time.monotonic() >= deadline:
                    raise LockAcquisitionError(
                        f"timed out after {timeout:.2f}s acquiring lock {lock_path} (WinError {win_err})",
                        lock_path=lock_path,
                        timeout=timeout,
                        last_error=win_err,
                    )
                delay = _sleep_backoff(delay, deadline)
                continue
            raise ctypes.WinError(win_err)
    except BaseException:
        _kernel32.CloseHandle(handle)
        raise


def _release_windows_file_lock(handle: int, ov: Any) -> None:
    try:
        _kernel32.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(ov))
    except Exception:
        pass
    finally:
        _kernel32.CloseHandle(handle)


def atomic_write_text(
    target: Path,
    content: str,
    *,
    encoding: str = "utf-8",
    newline: str | None = None,
    fsync: bool = True,
    replace_timeout: float = DEFAULT_REPLACE_TIMEOUT,
) -> None:
    """Atomically write text to target with bounded retries on Windows sharing conflicts."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    temporary = Path(name)
    replaced = False
    try:
        with os.fdopen(descriptor, "w", encoding=encoding, newline=newline) as handle:
            handle.write(content)
            handle.flush()
            if fsync:
                os.fsync(handle.fileno())
        deadline = time.monotonic() + max(0.0, float(replace_timeout))
        delay = 0.002
        while True:
            try:
                os.replace(temporary, target)
                replaced = True
                temporary = None
                break
            except PermissionError as error:
                if not _is_transient_windows_sharing_error(error):
                    raise
                if time.monotonic() >= deadline:
                    raise LockAcquisitionError(
                        f"timed out after {replace_timeout:.2f}s replacing {target} ({error})",
                        lock_path=target,
                        timeout=replace_timeout,
                        last_error=getattr(error, "winerror", None),
                    ) from error
                delay = _sleep_backoff(delay, deadline)
    finally:
        if not replaced and temporary is not None:
            try:
                temporary.unlink()
            except OSError:
                pass


def read_text_retry(
    path: Path,
    *,
    encoding: str = "utf-8",
    retry_timeout: float = DEFAULT_READ_RETRY_TIMEOUT,
) -> str:
    """Read UTF-8 text retrying transient Windows sharing conflicts."""
    path = Path(path)
    deadline = time.monotonic() + max(0.0, float(retry_timeout))
    delay = 0.002
    while True:
        try:
            return path.read_text(encoding=encoding)
        except PermissionError as error:
            if not _is_transient_windows_sharing_error(error):
                raise
            if time.monotonic() >= deadline:
                raise LockAcquisitionError(
                    f"timed out after {retry_timeout:.2f}s reading {path} ({error})",
                    lock_path=path,
                    timeout=retry_timeout,
                    last_error=getattr(error, "winerror", None),
                ) from error
            delay = _sleep_backoff(delay, deadline)


def _thread_lock_for(lock_path: Path) -> threading.Lock:
    """Return one in-process mutex per resolved lock-file path."""
    key = Path(lock_path).resolve(strict=False)
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def file_lock(lock_path: Path, *, mode: int | None = None, timeout: float | None = None):
    """Lock a sidecar file across threads and processes on POSIX and Windows."""
    lock_path = Path(lock_path)
    effective_timeout = _default_lock_timeout(timeout)
    deadline = time.monotonic() + effective_timeout
    thread_lock = _thread_lock_for(lock_path)
    if not thread_lock.acquire(timeout=effective_timeout):
        raise LockAcquisitionError(
            f"timed out after {effective_timeout:.2f}s acquiring in-process lock {lock_path}",
            lock_path=lock_path,
            timeout=effective_timeout,
        )
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            handle, ov = _acquire_windows_file_lock(lock_path, deadline, effective_timeout)
            try:
                yield
            finally:
                _release_windows_file_lock(handle, ov)
        else:
            import fcntl

            if mode is None:
                stream = lock_path.open("a+b")
            else:
                descriptor = os.open(lock_path, os.O_APPEND | os.O_CREAT | os.O_RDWR, mode)
                try:
                    os.chmod(lock_path, mode)
                    if stat.S_IMODE(lock_path.stat().st_mode) != mode:
                        raise OSError(f"could not secure lock file: {lock_path}")
                except BaseException:
                    os.close(descriptor)
                    raise
                stream = os.fdopen(descriptor, "a+b")
            with stream as handle:
                delay = 0.005
                while True:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError as error:
                        if time.monotonic() >= deadline:
                            raise LockAcquisitionError(
                                f"timed out after {effective_timeout:.2f}s acquiring lock {lock_path}",
                                lock_path=lock_path,
                                timeout=effective_timeout,
                            ) from error
                        delay = _sleep_backoff(delay, deadline)
                    except OSError as error:
                        if error.errno in (errno.EAGAIN, errno.EACCES) and time.monotonic() < deadline:
                            delay = _sleep_backoff(delay, deadline)
                            continue
                        if error.errno in (errno.EAGAIN, errno.EACCES):
                            raise LockAcquisitionError(
                                f"timed out after {effective_timeout:.2f}s acquiring lock {lock_path}",
                                lock_path=lock_path,
                                timeout=effective_timeout,
                            ) from error
                        raise
                try:
                    yield
                finally:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
    finally:
        thread_lock.release()


@contextmanager
def _evidence_lock(session_dir: Path):
    """Serialize ledger and anchor operations through their sidecar lock."""
    with file_lock(Path(session_dir) / ".evidence.lock"):
        yield


def anchor_path(session_dir: Path) -> Path:
    """Resolve the user-local anchor outside the project/session directory."""
    return Path.home() / ".gravitas" / "anchors" / f"{_session_key(session_dir)}.jsonl"


def _parse_anchor_records(content: str, session_key: str) -> tuple[list[dict], str | None]:
    records = []
    previous_hash = None
    for line_number, line in enumerate(content.splitlines(), 1):
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            return [], f"anchor line {line_number} is not JSON"
        if not isinstance(record, dict):
            return [], f"anchor line {line_number} is not an object"
        anchor_hash = record.pop("anchor_hash", None)
        if (record.get("session_key") != session_key
                or record.get("sequence") != line_number
                or record.get("previous_anchor_hash") != previous_hash
                or not isinstance(record.get("ledger_head"), str)
                or sha256(record) != anchor_hash):
            return [], f"anchor line {line_number} is invalid"
        record["anchor_hash"] = anchor_hash
        records.append(record)
        previous_hash = anchor_hash
    return records, None


def _anchor_records(path: Path, session_key: str) -> tuple[list[dict], str | None]:
    if not path.exists():
        return [], None
    return _parse_anchor_records(path.read_text(encoding="utf-8"), session_key)


#: Upgrade hint embedded in the unanchored-head deficit so pre-anchor
#: ledgers get a migration path instead of a bare failure.
BACKFILL_COMMAND = "gravitas verify --backfill-anchors --session-dir <session-dir>"


def _hashed_entries(ledger_path: Path) -> list[dict]:
    """Load ledger records that carry an event hash; skip anything else."""
    entries = []
    if not ledger_path.exists():
        return entries
    with ledger_path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict) and isinstance(entry.get("event_hash"), str):
                entries.append(entry)
    return entries


def _mark_anchor_pending(path: Path, event_hash: str, error: str) -> dict | None:
    """Flag the just-appended record when its anchor write failed.

    The ledger entry is already durable; rewriting its last line to carry
    ``anchor_pending: true`` keeps the failure visible to verification
    (fail-closed) without raising into hook/validator callers. The hash is
    recomputed over the flagged record so the chain stays internally valid.
    Returns the patched record, or None when the patch itself failed.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    index = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].strip()), None)
    if index is None:
        return None
    try:
        record = json.loads(lines[index])
    except json.JSONDecodeError:
        return None
    if not isinstance(record, dict) or record.get("event_hash") != event_hash:
        # Another process appended after us; leave its record untouched.
        return None
    record["anchor_pending"] = True
    record["anchor_error"] = error[:200]
    record.pop("event_hash", None)
    record["event_hash"] = sha256(record)
    lines[index] = canonical_json(record)
    temporary = None
    replaced = False
    try:
        descriptor, name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
        )
        temporary = Path(name)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        replace_deadline = time.monotonic() + DEFAULT_REPLACE_TIMEOUT
        replace_delay = 0.002
        while True:
            try:
                os.replace(temporary, path)
                replaced = True
                temporary = None
                break
            except PermissionError as error:
                if not _is_transient_windows_sharing_error(error) or time.monotonic() >= replace_deadline:
                    raise
                replace_delay = _sleep_backoff(replace_delay, replace_deadline)
        if os.name != "nt":
            try:
                directory_fd = os.open(
                    path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                )
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                # The replacement is already complete; some filesystems do
                # not support syncing directory descriptors.
                pass
    except OSError:
        if not replaced:
            return None
    finally:
        if temporary is not None:
            try:
                temporary.unlink()
            except OSError:
                pass
    return record


def _append_anchor(session_dir: Path, ledger_head: str) -> None:
    """Append an anchor; callers must hold the session evidence lock."""
    key = _session_key(session_dir)
    path = anchor_path(session_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(path.parent, 0o700)
        if stat.S_IMODE(path.parent.stat().st_mode) != 0o700:
            raise OSError(f"could not secure anchor directory: {path.parent}")
    with file_lock(path.with_suffix(".lock"), mode=0o600):
        descriptor = os.open(path, os.O_APPEND | os.O_CREAT | os.O_RDWR, 0o600)
        if os.name != "nt":
            try:
                os.chmod(path, 0o600)
                if stat.S_IMODE(path.stat().st_mode) != 0o600:
                    raise OSError(f"could not secure anchor file: {path}")
            except BaseException:
                os.close(descriptor)
                raise
        with os.fdopen(descriptor, "a+", encoding="utf-8") as handle:
            handle.seek(0)
            records, error = _parse_anchor_records(handle.read(), key)
            if error:
                raise ValueError(error)
            record = {
                "session_key": key,
                "sequence": len(records) + 1,
                "ledger_head": ledger_head,
                "previous_anchor_hash": records[-1]["anchor_hash"] if records else None,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
            record["anchor_hash"] = sha256(record)
            handle.seek(0, os.SEEK_END)
            handle.write(canonical_json(record) + "\n")
            handle.flush()
            os.fsync(handle.fileno())


def _archive_anchor_file(path: Path) -> Path:
    """Rename an anchor file to a timestamped archive path without deleting it."""
    stamp = int(time.time())
    candidate = path.with_name(f"{path.name}.archived.{stamp}")
    suffix = 0
    while candidate.exists():
        suffix += 1
        candidate = path.with_name(f"{path.name}.archived.{stamp}.{suffix}")
    os.replace(path, candidate)
    return candidate


def archive_stale_anchor(session_dir: Path) -> Path | None:
    """Archive a prior anchor only before a workspace session has started.

    Workspace state such as ``state.json`` is editable and cannot authorize
    rotation after a contract or evidence ledger exists. A trusted fresh
    SessionStart calls this before creating either file.
    """
    path = anchor_path(session_dir)
    if not path.exists():
        return None
    with _evidence_lock(session_dir):
        with file_lock(path.with_suffix(".lock"), mode=0o600):
            if not path.exists():
                return None
            if (session_dir / "contract.json").exists() or (session_dir / "evidence.jsonl").exists():
                return None
            return _archive_anchor_file(path)


def resolution_links(
    session_dir: Path,
    *,
    source: str,
    file: str | None = None,
    criterion_ids: list[str] | None = None,
) -> list[str]:
    """Link post-resolution evidence to the failures it helps close."""
    path = session_dir / "failures.jsonl"
    if not path.exists():
        return []
    latest_by_fingerprint = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        fingerprint = entry.get("fingerprint")
        if isinstance(fingerprint, str) and fingerprint:
            latest_by_fingerprint[fingerprint] = entry

    links = []
    for marker in latest_by_fingerprint.values():
        if marker.get("resolved") is not True:
            continue
        identifier = marker.get("resolution_id", marker.get("fingerprint"))
        if not isinstance(identifier, str):
            continue
        if source == "read":
            targets = marker.get("required_reads", ["*"])
            if not isinstance(targets, list):
                targets = ["*"]
            matches_file = file and any(
                target == "*"
                or (
                    isinstance(target, str)
                    and os.path.normcase(os.path.abspath(target))
                    == os.path.normcase(os.path.abspath(file))
                )
                for target in targets
            )
            if not matches_file:
                continue
        elif source == "validator":
            required = marker.get("criterion_ids", [])
            if not isinstance(required, list) or not set(required).intersection(criterion_ids or []):
                continue
        else:
            continue
        links.append(identifier)
    return sorted(set(links))


def resolution_records(evidence: list) -> dict[str, dict]:
    """Index hash-linked failure-resolution entries by their resolution ID."""
    return {
        entry["resolution_id"]: entry
        for entry in evidence
        if isinstance(entry, dict)
        and entry.get("source") == "failure_resolution"
        and isinstance(entry.get("resolution_id"), str)
        and entry.get("resolution_id")
        and isinstance(entry.get("event_hash"), str)
    }


def resolution_matches(marker: dict, record: dict | None) -> bool:
    """Bind the mutable failure-log marker to its anchored ledger record."""
    if not record or marker.get("resolved") is not True:
        return False
    return all(
        marker.get(field) == record.get(field)
        for field in (
            "fingerprint", "resolution_id", "reason", "timestamp",
            "required_reads", "criterion_ids",
        )
    )


def verified_resolution_records(session_dir: Path) -> dict[str, dict]:
    """Return resolution records only when the ledger still verifies to its anchor."""
    valid, _ = verify_with_anchor(session_dir)
    if not valid:
        return {}
    path = session_dir / "evidence.jsonl"
    evidence = []
    if path.exists():
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    evidence.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return resolution_records(evidence)


def load_failures(session_dir: Path) -> list[dict]:
    """Load failure and resolution markers from ``failures.jsonl``."""
    failures_path = session_dir / "failures.jsonl"
    if not failures_path.exists():
        return []
    failures: list[dict] = []
    raw = failures_path.read_bytes()
    try:
        contents = raw.decode("utf-8")
    except UnicodeDecodeError:
        contents = raw.decode("utf-8", errors="replace")
        failures.append({"_ledger_corrupt": True, "message": "failure ledger contains invalid UTF-8"})
    for line in contents.splitlines():
        line = line.strip()
        if line:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict):
                failures.append(entry)
    return failures


def active_failures(failures: list, resolutions: dict) -> list[dict]:
    """Apply resolution markers in order so a later failure re-arms its ban."""
    latest_by_fingerprint: dict[str, dict] = {}
    unkeyed: list[dict] = []
    for entry in failures:
        if not isinstance(entry, dict):
            continue
        fingerprint = entry.get("fingerprint")
        if not fingerprint:
            if not resolution_matches(entry, resolutions.get(entry.get("resolution_id"))):
                unkeyed.append(entry)
            continue
        latest_by_fingerprint[fingerprint] = entry
    return unkeyed + [
        entry for entry in latest_by_fingerprint.values()
        if not resolution_matches(entry, resolutions.get(entry.get("resolution_id")))
    ]


def last_event_hash(path: Path) -> str | None:
    if not path.parent.exists():
        return None
    with _evidence_lock(path.parent):
        valid, reason = _verify_chain_unlocked(path)
        if not valid:
            raise ValueError(f"evidence ledger is invalid: {reason}")
        return _last_event_hash_unlocked(path)


def _last_event_hash_unlocked(path: Path) -> str | None:
    if not path.exists():
        return None
    last = None
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict) and isinstance(entry.get("event_hash"), str):
                last = entry["event_hash"]
    return last


@lru_cache(maxsize=1)
def _evidence_validator():
    """Load the canonical evidence schema from a checkout, install, or bundle."""
    try:
        import jsonschema
    except ImportError as error:
        raise ValueError("evidence schema validation requires the jsonschema package") from error

    module_path = Path(__file__).resolve()
    candidates = [
        module_path.with_name("evidence.schema.json"),
        module_path.parents[3] / "schemas" / "evidence.schema.json",
    ]
    schema_path = next((path for path in candidates if path.is_file()), None)
    if schema_path is None:
        raise ValueError("evidence schema is unavailable beside the runtime or in its installation")
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        jsonschema.Draft7Validator.check_schema(schema)
    except (OSError, json.JSONDecodeError, jsonschema.SchemaError) as error:
        raise ValueError(f"evidence schema could not be loaded: {error}") from error
    return jsonschema.Draft7Validator(
        schema, format_checker=jsonschema.FormatChecker()
    )


def _validate_evidence_record(record: dict) -> None:
    errors = sorted(
        _evidence_validator().iter_errors(record),
        key=lambda error: tuple(str(part) for part in error.absolute_path),
    )
    if errors:
        error = errors[0]
        location = "/" + "/".join(str(part) for part in error.absolute_path)
        raise ValueError(f"evidence record schema violation at {location}: {error.message}")


def append_evidence(session_dir: Path, entry: dict) -> dict:
    """Append a timestamped, hash-linked record under the session lock.

    The ledger append is durable first; the user-local anchor follows. An
    anchor-store failure (read-only home, unsecurable directory, corrupt
    anchor file) never raises: the entry is flagged ``anchor_pending`` so
    verification and the stop gate stay fail-closed while hooks keep
    running without tracebacks.
    """
    session_dir.mkdir(parents=True, exist_ok=True)
    path = session_dir / "evidence.jsonl"
    with _evidence_lock(session_dir):
        path.touch(exist_ok=True)
        valid, reason = _verify_chain_unlocked(path)
        if not valid:
            raise ValueError(f"refusing to append to invalid evidence ledger: {reason}")
        previous = _last_event_hash_unlocked(path)
        record = dict(entry)
        record.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
        record["previous_event_hash"] = previous
        hashed = dict(record)
        record["event_hash"] = sha256(hashed)
        _validate_evidence_record(record)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(canonical_json(record) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        # Keep the ledger lock until the corresponding anchor or pending
        # marker is durable. Otherwise concurrent writers can anchor heads
        # out of order or append after a record before its hash is repaired.
        try:
            _append_anchor(session_dir, record["event_hash"])
        except (OSError, ValueError) as error:
            patched = _mark_anchor_pending(path, record["event_hash"], str(error))
            if patched is not None:
                record = patched
    return record


def _verify_chain_unlocked(path: Path) -> tuple[bool, str]:
    """Verify all records that opt into the chain; legacy records remain valid."""
    previous = None
    if not path.exists():
        return True, "empty ledger"
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                return False, f"line {line_number} is not JSON"
            if not isinstance(entry, dict):
                return False, f"line {line_number} is not an object"
            if "event_hash" not in entry:
                continue
            recorded_hash = entry.pop("event_hash")
            recorded_previous = entry.get("previous_event_hash")
            if recorded_previous != previous:
                return False, f"line {line_number} has an unexpected previous_event_hash"
            if not isinstance(recorded_hash, str) or sha256(entry) != recorded_hash:
                return False, f"line {line_number} hash mismatch"
            previous = recorded_hash
    return True, "chain valid"


def verify_chain(path: Path) -> tuple[bool, str]:
    """Verify a ledger while writers and repairs are excluded."""
    if not path.parent.exists():
        return True, "empty ledger"
    try:
        with _evidence_lock(path.parent):
            return _verify_chain_unlocked(path)
    except (OSError, UnicodeError) as error:
        return False, f"evidence ledger lock or read failed ({error})"


def _verify_with_anchor_unlocked(session_dir: Path) -> tuple[bool, str]:
    """Require every externally anchored head and the current ledger head to match.

    Fail-closed throughout: a broken anchor store, a pending anchor, or an
    unanchored head all report a deficit (never a traceback), so breaking
    the anchor directory blocks completion instead of allowing it. Pending
    flags covered by a later anchor need no deficit: the hash chain commits
    the whole prefix to the anchored head.
    """
    ledger_path = session_dir / "evidence.jsonl"
    valid, reason = _verify_chain_unlocked(ledger_path)
    if not valid:
        return valid, reason

    entries = _hashed_entries(ledger_path)
    if not entries:
        return True, "no anchored evidence"

    ledger_heads = [entry["event_hash"] for entry in entries]
    key = _session_key(session_dir)
    try:
        anchors, error = _anchor_records(anchor_path(session_dir), key)
    except OSError as error:
        return False, (f"anchor store unreadable ({error}); completion blocked "
                       "until the anchor directory is readable again")
    if error:
        return False, error
    if not anchors:
        if any(entry.get("anchor_pending") for entry in entries):
            return False, ("anchor pending — the anchor store write failed; "
                           "re-run verify once the anchor directory is writable")
        return False, ("ledger head not anchored — this ledger predates anchoring; "
                       f"run `{BACKFILL_COMMAND}` on this trusted ledger to anchor its head")
    head_index = 0
    for anchor in anchors:
        try:
            head_index = ledger_heads.index(anchor["ledger_head"], head_index) + 1
        except ValueError:
            return False, "anchored head missing from evidence ledger"
    if anchors[-1]["ledger_head"] != ledger_heads[-1]:
        tail = entries[head_index:]
        if any(entry.get("anchor_pending") for entry in tail):
            return False, ("anchor pending — the anchor store write failed; "
                           "re-run verify once the anchor directory is writable")
        return False, "ledger head not anchored (latest anchor does not match the ledger head)"
    return True, "chain valid; ledger head anchored"


def verify_with_anchor(session_dir: Path) -> tuple[bool, str]:
    """Verify the ledger and its anchor as one serialized snapshot."""
    session_dir = Path(session_dir)
    if not session_dir.exists():
        return True, "no anchored evidence"
    try:
        with _evidence_lock(session_dir):
            return _verify_with_anchor_unlocked(session_dir)
    except (OSError, UnicodeError) as error:
        return False, f"evidence ledger lock or read failed ({error})"


def _backfill_anchors_unlocked(session_dir: Path) -> tuple[bool, str]:
    """Anchor the current head of a pre-existing ledger into the local chain.

    Upgrade path for ledgers written before anchoring existed: verify the
    hash chain, then append an anchor for the current head. Only run this
    on a ledger you trust — anchoring legitimizes whatever the head
    commits to. A broken chain or a corrupt anchor chain refuses
    (fail-closed) instead of resetting history.
    """
    ledger_path = session_dir / "evidence.jsonl"
    valid, reason = _verify_chain_unlocked(ledger_path)
    if not valid:
        return False, reason
    entries = _hashed_entries(ledger_path)
    if not entries:
        return True, "no anchored evidence"
    key = _session_key(session_dir)
    try:
        anchors, error = _anchor_records(anchor_path(session_dir), key)
    except OSError as error:
        return False, (f"anchor store unreadable ({error}); completion blocked "
                       "until the anchor directory is readable again")
    if error:
        return False, error
    if anchors and anchors[-1]["ledger_head"] == entries[-1]["event_hash"]:
        return True, "chain valid; ledger head anchored"
    try:
        _append_anchor(session_dir, entries[-1]["event_hash"])
    except (OSError, ValueError) as error:
        return False, (f"anchor backfill failed ({error}); "
                       "re-run once the anchor directory is writable")
    return True, "chain valid; ledger head anchored"


def backfill_anchors(session_dir: Path) -> tuple[bool, str]:
    """Backfill an anchor while excluding appends and other verifiers."""
    session_dir = Path(session_dir)
    if not session_dir.exists():
        return True, "no anchored evidence"
    try:
        with _evidence_lock(session_dir):
            return _backfill_anchors_unlocked(session_dir)
    except (OSError, UnicodeError) as error:
        return False, f"evidence ledger lock or read failed ({error})"
