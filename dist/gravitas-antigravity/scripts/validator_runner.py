#!/usr/bin/env python3
"""Run a validator and capture the only completion-grade runtime evidence.

Hook payloads are telemetry, not proof: Antigravity's documented PostToolUse
payload does not promise stdout or an exit code. This runner owns execution and
records the command's exit status, bounded digests, and a hash-linked event.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from hook_runtime import ensure_jsonschema_runtime

from evidence_chain import append_evidence, last_event_hash, resolution_links, sha256, verify_with_anchor
from gravitas_action import confine_cwd

#: Default wall-clock bound per validator execution (seconds).
DEFAULT_TIMEOUT = 300
#: Bytes of stdout/stderr retained for hashing/diagnosis (rest discarded).
OUTPUT_CAP = 1_000_000


def run_bounded(command: list[str], cwd: Path, timeout: int) -> tuple[int, bytes, bytes, bool, int, bool]:
    """Return exit code, capped output, timeout, duration, and leftover-process flag."""
    start = time.monotonic()
    with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
        proc = subprocess.Popen(command, cwd=cwd, stdout=out_f, stderr=err_f,
                                start_new_session=(os.name == "posix"))

        def kill_group() -> None:
            if os.name == "posix":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            elif proc.poll() is None:
                proc.kill()

        try:
            rc, timed_out = proc.wait(timeout=timeout), False
        except subprocess.TimeoutExpired:
            kill_group()
            proc.wait()
            rc, timed_out = 124, True
        except BaseException:
            kill_group()
            proc.wait()
            raise
        leftover_processes = False
        if not timed_out and os.name == "posix":
            try:
                os.killpg(proc.pid, 0)
            except ProcessLookupError:
                pass
            else:
                # A successful parent is not a completed validation while
                # its background processes may still modify the workspace.
                kill_group()
                leftover_processes = True
        elapsed_ms = round((time.monotonic() - start) * 1000)
        out_f.seek(0)
        err_f.seek(0)
        return (rc, out_f.read(OUTPUT_CAP + 1)[:OUTPUT_CAP], err_f.read(OUTPUT_CAP + 1)[:OUTPUT_CAP],
                timed_out, elapsed_ms, leftover_processes)


def git_snapshot(cwd: Path) -> dict:
    """Hash Git's index and enumerated file contents, without storing contents.

    Ignored files are outside this snapshot. Submodules, special files, and
    symlinks escaping the worktree are reported as unavailable rather than
    silently represented as an empty tree.
    """
    unavailable = {"git_head": None, "working_tree_sha256": None, "git_snapshot_status": "unavailable"}
    try:
        probe = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                               capture_output=True, check=False, timeout=10)
        if probe.returncode != 0:
            has_git = any((directory / ".git").exists() for directory in (cwd, *cwd.parents))
            return {**unavailable, "git_snapshot_status": "unavailable" if has_git else "not_git"}
        root = Path(os.fsdecode(probe.stdout.rstrip(b"\n"))).resolve()
        def git(*args: str) -> bytes:
            result = subprocess.run(["git", *args], cwd=root, capture_output=True, check=False, timeout=10)
            if result.returncode:
                raise ValueError("git snapshot enumeration failed")
            return result.stdout
        head_result = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=root,
                                     capture_output=True, check=False, timeout=10)
        if head_result.returncode == 0:
            head = head_result.stdout.strip().decode("ascii")
        else:
            symbolic = git("symbolic-ref", "--quiet", "HEAD").strip()
            reference = subprocess.run(["git", "show-ref", "--verify", "--quiet", os.fsdecode(symbolic)],
                                       cwd=root, capture_output=True, check=False, timeout=10)
            if reference.returncode != 1:
                raise ValueError("Git HEAD could not be resolved")
            head = None  # Unborn branch with a valid symbolic HEAD.
        index = git("ls-files", "--stage", "-z")
        paths = git("ls-files", "--cached", "--others", "--exclude-standard", "-z")
        tracked = {item.partition(b"\t")[2] for item in index.split(b"\0") if item}
        digest = hashlib.sha256()
        digest.update(hashlib.sha256(index).digest())
        for raw in sorted(set(paths.split(b"\0")) - {b""}):
            # Runtime files are not workspace source, unless explicitly tracked.
            if raw not in tracked and (raw == b".gravitas" or raw.startswith(b".gravitas/")):
                continue
            name = os.fsdecode(raw)
            relative = Path(name)
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("invalid Git path")
            path = root / relative
            digest.update(len(raw).to_bytes(8, "big"))
            digest.update(raw)
            try:
                info = path.lstat()
            except FileNotFoundError:
                digest.update(b"missing")
                continue
            digest.update(str(stat.S_IMODE(info.st_mode)).encode("ascii") + b"\0")
            if stat.S_ISLNK(info.st_mode):
                digest.update(b"symlink\0" + os.fsencode(os.readlink(path)) + b"\0")
            resolved = path.resolve()
            if not resolved.is_relative_to(root) or not resolved.is_file():
                raise ValueError("unavailable Git snapshot target")
            before = resolved.stat()
            content = hashlib.sha256()
            with resolved.open("rb") as handle:
                for chunk in iter(lambda: handle.read(131072), b""):
                    content.update(chunk)
            after = resolved.stat()
            if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
                raise ValueError("file changed while snapshotting")
            digest.update(content.digest())
        return {"git_head": head, "working_tree_sha256": digest.hexdigest(), "git_snapshot_status": "captured"}
    except (OSError, ValueError, UnicodeError, subprocess.TimeoutExpired):
        return unavailable


def opencode_session_key(session_dir: Path, cwd: Path) -> str | None:
    """Recognize only the canonical per-session OpenCode evidence directory."""
    try:
        resolved = Path(session_dir).resolve()
        sessions = (Path(cwd).resolve() / ".gravitas" / "sessions").resolve()
        name = resolved.name
        key = name.removeprefix("opencode-")
        if (resolved.parent != sessions or not name.startswith("opencode-")
                or len(key) != 64 or any(char not in "0123456789abcdef" for char in key)):
            return None
        return key
    except OSError:
        return None


def load_contract(session_dir: Path) -> dict:
    path = session_dir / "contract.json"
    if not path.exists():
        raise ValueError("session has no contract.json; initialize a structured Gravitas contract first")
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError("contract.json must contain an object")
    return loaded


def validate_invocation(contract: dict, validator_id: str, criterion_ids: list[str], command: list[str]) -> None:
    """Bind runner evidence to the declared validator and acceptance criteria."""
    validators = {item.get("id"): item for item in contract.get("validators", []) if isinstance(item, dict)}
    validator = validators.get(validator_id)
    if not validator:
        raise ValueError(f"validator_id {validator_id!r} is not declared by this contract")
    declared = validator.get("command")
    if not isinstance(declared, list) or not declared or not all(isinstance(part, str) for part in declared):
        raise ValueError(
            f"validator {validator_id!r} must declare its command as a non-empty argv array of strings "
            f"(got {type(declared).__name__}); string-form commands are not supported"
        )
    if command != declared:
        raise ValueError("validator command differs from the contract declaration")

    criteria = {
        item.get("id"): item
        for item in contract.get("acceptance_criteria", [])
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    unknown = sorted(set(criterion_ids) - set(criteria))
    if unknown:
        raise ValueError("unknown structured criterion ID(s): " + ", ".join(unknown))
    allowed_by_validator = set(validator.get("criterion_ids", []))
    if allowed_by_validator and not set(criterion_ids).issubset(allowed_by_validator):
        raise ValueError("criterion ID is not assigned to this validator")
    for criterion_id in criterion_ids:
        assigned = criteria[criterion_id].get("validators", [])
        if assigned and validator_id not in assigned:
            raise ValueError(f"validator {validator_id!r} is not assigned to criterion {criterion_id!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a Gravitas-owned validator")
    parser.add_argument("--session-dir", required=True)
    parser.add_argument("--validator-id", required=True)
    parser.add_argument("--criterion-id", action="append", default=[])
    parser.add_argument("--cwd", default=".")
    parser.add_argument("--native-operation-id", help=argparse.SUPPRESS)
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                        help="wall-clock bound in seconds for the validator command")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Command after --")
    args = parser.parse_args()
    if not args.command or args.command[0] != "--":
        parser.error("pass the validator command after --")
    command = args.command[1:]
    if not command:
        parser.error("validator command cannot be empty")
    session_dir, cwd_arg = Path(args.session_dir), args.cwd
    try:
        cwd = confine_cwd(cwd_arg)
    except ValueError as error:
        parser.error(str(error))
    try:
        contract = load_contract(session_dir)
        validate_invocation(contract, args.validator_id, args.criterion_id, command)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))
    contract_sha256 = sha256(contract)
    if args.native_operation_id:
        valid, _ = verify_with_anchor(session_dir)
        if not valid:
            parser.error("native validator intent is not anchored")
        try:
            entries = [json.loads(line) for line in (session_dir / "evidence.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        except (OSError, ValueError) as error:
            parser.error(f"native validator intent is unreadable: {error}")
        intents = [entry for entry in entries if isinstance(entry, dict)
                   and entry.get("source") == "write" and entry.get("mutation_kind") == "native_validator"
                   and entry.get("mutation_phase") == "intent" and entry.get("mutation_id") == args.native_operation_id]
        if (len(intents) != 1 or intents[0].get("validator_id") != args.validator_id
                or intents[0].get("criterion_ids") != args.criterion_id
                or intents[0].get("contract_sha256") != contract_sha256
                or intents[0].get("native_validator_command_sha256") != sha256(command)
                or any(isinstance(entry, dict) and entry.get("source") == "validator"
                       and entry.get("native_operation_id") == args.native_operation_id for entry in entries)):
            parser.error("native validator intent is missing, mismatched, or already used")
    try:
        start_head = last_event_hash(session_dir / "evidence.jsonl")
    except (OSError, ValueError) as error:
        print(json.dumps({"verdict": "FAIL", "evidence_error": f"cannot read validation boundary: {error}"}))
        return 1
    if args.native_operation_id and start_head != intents[0].get("event_hash"):
        parser.error("native validator must start immediately after its anchored intent")
    before_snapshot = git_snapshot(cwd)
    if args.native_operation_id and before_snapshot["git_snapshot_status"] != "captured":
        print(json.dumps({"verdict": "FAIL", "evidence_error": "native validation requires a captured Git snapshot"}))
        return 1
    from gravitas_evidence import capture_opencode_mutation_cursor
    open_code_key = opencode_session_key(session_dir, cwd)
    open_code_cursor = (capture_opencode_mutation_cursor(cwd / ".gravitas" / "opencode-completions.jsonl")
                        if open_code_key is not None else None)
    open_code_ledger_incomplete = open_code_key is not None and open_code_cursor is None
    rc, out_b, err_b, timed_out, elapsed_ms, leftover_processes = run_bounded(command, cwd, args.timeout)
    after_snapshot = git_snapshot(cwd)
    snapshot_incomplete = "unavailable" in (before_snapshot["git_snapshot_status"], after_snapshot["git_snapshot_status"])
    snapshot_changed = (None if snapshot_incomplete or
                        before_snapshot["git_snapshot_status"] == after_snapshot["git_snapshot_status"] == "not_git"
                        else before_snapshot != after_snapshot)
    try:
        contract_changed = sha256(load_contract(session_dir)) != contract_sha256
    except (OSError, ValueError):
        contract_changed = True
    # Durable output is intentionally digest-only; callers can retain verbose logs elsewhere.
    verdict = "FAIL" if (timed_out or rc != 0 or leftover_processes or contract_changed
                         or snapshot_incomplete or snapshot_changed or open_code_ledger_incomplete) else "PASS"
    record = {
        "source": "validator",
        "validator_id": args.validator_id,
        "criterion_ids": args.criterion_id,
        "resolution_ids": resolution_links(
            session_dir, source="validator", criterion_ids=args.criterion_id
        ),
        "command": command,
        "command_sha256": sha256(command),
        "contract_sha256": contract_sha256,
        "contract_changed": contract_changed,
        "validation_start_head": start_head,
        **({"native_operation_id": args.native_operation_id} if args.native_operation_id else {}),
        "working_directory": str(cwd),
        "source_snapshot_changed": snapshot_changed,
        "source_snapshot_incomplete": snapshot_incomplete,
        "exit_code": rc,
        "stdout_sha256": hashlib.sha256(out_b).hexdigest(),
        "stderr_sha256": hashlib.sha256(err_b).hexdigest(),
        "duration_ms": elapsed_ms,
        "timed_out": timed_out,
        "leftover_processes": leftover_processes,
        **({"opencode_session_key": open_code_key,
            "opencode_mutation_generation": open_code_cursor[0] if open_code_cursor else None,
            "opencode_mutation_prefix_sha256": open_code_cursor[1] if open_code_cursor else None,
            "opencode_mutation_ledger_incomplete": open_code_ledger_incomplete}
           if open_code_key is not None else {}),
        "evidence": f"validator {args.validator_id} " + (
            "timed out" if timed_out else
            f"exited {rc} with background processes" if leftover_processes else f"exited {rc}"
        ) + ("; contract changed or became unreadable" if contract_changed else "")
          + ("; Git snapshot incomplete" if snapshot_incomplete else "")
          + ("; Git snapshot changed" if snapshot_changed else "")
          + ("; OpenCode mutation ledger incomplete" if open_code_ledger_incomplete else ""),
        "verdict": verdict,
        **after_snapshot,
    }
    try:
        saved = append_evidence(session_dir, record)
    except (OSError, ValueError) as error:
        # The validator ran; only its evidence record was lost. Report the
        # loss explicitly (fail-closed: the gate requires the ledger entry)
        # instead of dying with a traceback that breaks the JSON protocol.
        print(json.dumps({"verdict": verdict, "exit_code": rc,
                          "timed_out": timed_out,
                          "evidence_error": f"evidence append failed: {error}"}))
        return 1
    print(json.dumps({"verdict": saved["verdict"], "exit_code": rc,
                      "timed_out": timed_out, "leftover_processes": leftover_processes,
                      "contract_changed": contract_changed,
                      "source_snapshot_changed": snapshot_changed,
                      "source_snapshot_incomplete": snapshot_incomplete,
                      **({"opencode_mutation_ledger_incomplete": open_code_ledger_incomplete}
                         if open_code_key is not None else {}),
                      "event_hash": saved["event_hash"]}))
    return 1 if verdict == "FAIL" and rc == 0 else rc


if __name__ == "__main__":
    ensure_jsonschema_runtime()
    raise SystemExit(main())
