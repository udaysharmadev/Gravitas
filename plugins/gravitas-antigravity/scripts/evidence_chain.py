"""Append-only, hash-linked evidence records with user-local head anchors.

Anchors detect project-ledger rewrites only while the per-user anchor directory
remains outside the attacker-controlled write scope; they do not authenticate
against a same-user process that can rewrite both locations.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[Path, threading.Lock] = {}


def _thread_lock_for(path: Path) -> threading.Lock:
    """Return one in-process mutex per resolved lock path."""
    key = Path(path).resolve(strict=False)
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def file_lock(lock_path: Path, *, mode: int | None = None, timeout: float = 30.0):
    """Serialize access across threads and processes via a dedicated lock file.

    On Windows, ``msvcrt.locking`` enforces mandatory byte-range locks, so
    callers should pass a sidecar ``.lock`` path rather than locking the data
    file directly (which would block separate read/repair handles).
    """
    lock_path = Path(lock_path)
    with _thread_lock_for(lock_path):
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            import msvcrt

            with lock_path.open("a+b") as handle:
                if handle.seek(0, os.SEEK_END) == 0:
                    handle.write(b"\0")
                    handle.flush()
                deadline = time.monotonic() + timeout
                while True:
                    handle.seek(0)
                    try:
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as error:
                        if (
                            error.errno not in (errno.EACCES, errno.EDEADLK, errno.EAGAIN)
                            or time.monotonic() >= deadline
                        ):
                            raise
                        time.sleep(0.01)
                try:
                    yield
                finally:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            if mode is not None:
                descriptor = os.open(lock_path, os.O_APPEND | os.O_CREAT | os.O_RDWR, mode)
                try:
                    os.chmod(lock_path, mode)
                    if stat.S_IMODE(lock_path.stat().st_mode) != mode:
                        raise OSError(f"could not secure lock file: {lock_path}")
                except BaseException:
                    os.close(descriptor)
                    raise
                stream = os.fdopen(descriptor, "a+b")
            else:
                stream = lock_path.open("a+b")
            with stream as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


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
    try:
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        return None
    return record


def _append_anchor(session_dir: Path, ledger_head: str) -> None:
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


def last_event_hash(path: Path) -> str | None:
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


def append_evidence(session_dir: Path, entry: dict) -> dict:
    """Atomically append a timestamped, hash-linked record.

    The ledger append is durable first; the user-local anchor follows. An
    anchor-store failure (read-only home, unsecurable directory, corrupt
    anchor file) never raises: the entry is flagged ``anchor_pending`` so
    verification and the stop gate stay fail-closed while hooks keep
    running without tracebacks.
    """
    session_dir.mkdir(parents=True, exist_ok=True)
    path = session_dir / "evidence.jsonl"
    # Sidecar lock serializes competing threads and hook processes on both POSIX and Windows.
    with file_lock(session_dir / ".evidence.lock"):
        path.touch(exist_ok=True)
        previous = last_event_hash(path)
        record = dict(entry)
        record.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
        record["previous_event_hash"] = previous
        hashed = dict(record)
        record["event_hash"] = sha256(hashed)
        with path.open("a+", encoding="utf-8") as handle:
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


def verify_chain(path: Path) -> tuple[bool, str]:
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


def verify_with_anchor(session_dir: Path) -> tuple[bool, str]:
    """Require every externally anchored head and the current ledger head to match.

    Fail-closed throughout: a broken anchor store, a pending anchor, or an
    unanchored head all report a deficit (never a traceback), so breaking
    the anchor directory blocks completion instead of allowing it. Pending
    flags covered by a later anchor need no deficit: the hash chain commits
    the whole prefix to the anchored head.
    """
    ledger_path = session_dir / "evidence.jsonl"
    valid, reason = verify_chain(ledger_path)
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


def backfill_anchors(session_dir: Path) -> tuple[bool, str]:
    """Anchor the current head of a pre-existing ledger into the local chain.

    Upgrade path for ledgers written before anchoring existed: verify the
    hash chain, then append an anchor for the current head. Only run this
    on a ledger you trust — anchoring legitimizes whatever the head
    commits to. A broken chain or a corrupt anchor chain refuses
    (fail-closed) instead of resetting history.
    """
    ledger_path = session_dir / "evidence.jsonl"
    valid, reason = verify_chain(ledger_path)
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
