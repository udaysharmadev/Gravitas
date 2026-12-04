#!/usr/bin/env python3
"""Opt-in adversarial verifier: boundary and property checks in a disposable sandbox.

Generated cases are hypotheses, NEVER oracles. Only independently valid oracles
(project validators, hidden acceptance tests, differential reference oracles, or
structural/contract properties) may gate completion. Hallucinated expected
outputs from a model are explicitly rejected as completion evidence.

Sandbox limitations (honest accounting):
    This runner executes candidate code in a disposable ``mkdtemp`` worktree
    with an ``ALLOWED_COMMAND``-style argv pin, wall-clock timeout, bounded
    readback of disk-backed stdout/stderr/result files, Python-level FS write
    confinement, and Python-level network egress blocking. No disk quota is
    enforced, so candidate output can grow temporary files until the process
    exits or times out. It is NOT an OS/kernel sandbox: there is no mount
    namespace, seccomp filter, or cgroup CPU/RAM limit, and native C extensions
    or external binaries at the same UID are not kernel-isolated.
"""
from __future__ import annotations

import ast
from contextlib import ExitStack
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from gravitas_action import classify_shell
from gravitas_verify import expand_cases

DEFAULT_TIMEOUT = 10
DEFAULT_OUTPUT_CAP = 4000
MAX_OVERHEAD_MS = 5000

INDEPENDENT_ORACLES = frozenset({
    "project_validator",
    "hidden_validator",
    "property",
    "differential",
})
REJECTED_ORACLE_SOURCES = frozenset({"generated", "model", "hallucinated", "llm", "self_claim"})

SANDBOX_LIMITATIONS = (
    "disposable mkdtemp worktree + Python runtime policy guard; not an OS/kernel sandbox",
    "no mount namespace, seccomp, or cgroup CPU/RAM limit",
    "Python-level socket/open guards do not isolate native C extensions or external binaries",
)


def is_enabled(enabled: bool | None = None) -> bool:
    """Return True only when adversarial verification is explicitly opted into."""
    if enabled is not None:
        return bool(enabled)
    return os.environ.get("GRAVITAS_ADVERSARIAL_VERIFY", "").strip().lower() in {"1", "true", "yes", "on"}


def validate_adversarial_evidence(record: dict[str, Any]) -> tuple[bool, str]:
    """Reject hallucinated/model-generated expected outputs as completion evidence.

    Generated inputs are hypotheses; only independently valid oracles may count.
    """
    if not isinstance(record, dict):
        return False, "evidence record must be an object"
    source = str(record.get("oracle_source", "")).strip().lower()
    if source in REJECTED_ORACLE_SOURCES or source not in INDEPENDENT_ORACLES:
        return False, (
            f"rejected oracle_source {source!r}: generated/hallucinated expected outputs "
            "are hypotheses, never completion evidence"
        )
    if record.get("hallucinated_expected_output"):
        return False, "rejected: hallucinated_expected_output cannot gate completion"
    return True, "valid independent oracle"


def extract_changed_functions(source: str) -> list[dict[str, Any]]:
    """Extract top-level function signatures via AST without binding internal names."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    functions: list[dict[str, Any]] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            positional = len(node.args.posonlyargs) + len(node.args.args)
            defaults = len(node.args.defaults)
            min_args = max(0, positional - defaults)
            functions.append({
                "name": node.name,
                "min_args": min_args,
                "max_args": None if node.args.vararg else positional,
            })
    return functions


def _inside_worktree(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative:
        raise ValueError("path is required")
    resolved_root = root.resolve()
    resolved = (root / relative).resolve()
    try:
        resolved.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(f"path escapes sandbox worktree: {relative}") from exc
    return resolved


def _copy_regular_file(src: Path, dst: Path) -> None:
    info = src.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"refusing non-regular file: {src}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(src, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"refusing non-regular file descriptor: {src}")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read()
    finally:
        os.close(fd)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    if os.name != "nt":
        dst.chmod(0o600)


def create_sandbox_worktree(prefix: str = "gravitas-adv-") -> Path:
    """Create a private disposable worktree for adversarial checks."""
    worktree = Path(tempfile.mkdtemp(prefix=prefix))
    if os.name != "nt":
        os.chmod(worktree, 0o700)
        if stat.S_IMODE(worktree.stat().st_mode) != 0o700:
            shutil.rmtree(worktree, ignore_errors=True)
            raise OSError(f"could not secure sandbox worktree permissions: {worktree}")
    return worktree


def validate_sandbox_command(command: list[str], allowed_script: Path) -> tuple[bool, str]:
    """Enforce ALLOWED_COMMAND-style argv pinning (no shell=True, pinned runner)."""
    if not isinstance(command, list) or len(command) < 2:
        return False, "COMMAND_DENIED: invalid argv"
    if Path(command[0]).resolve() != Path(sys.executable).resolve():
        return False, "COMMAND_DENIED: interpreter must match sys.executable"
    if Path(command[1]).resolve() != allowed_script.resolve():
        return False, "COMMAND_DENIED: runner script is not pinned"
    joined = " ".join(str(part) for part in command[2:])
    if joined:
        classification = classify_shell(joined)
        if classification.get("network"):
            return False, "NETWORK_DENIED: network command blocked by policy"
    return True, "ok"


def run_sandboxed_process(
    command: list[str],
    cwd: Path,
    allowed_script: Path,
    *,
    timeout: int = DEFAULT_TIMEOUT,
    output_cap: int = DEFAULT_OUTPUT_CAP,
) -> dict[str, Any]:
    """Execute a pinned command in the sandbox worktree with timeout and output cap."""
    ok, reason = validate_sandbox_command(command, allowed_script)
    if not ok:
        return {
            "returncode": 126,
            "output": reason,
            "result": "",
            "result_truncated": False,
            "timed_out": False,
            "truncated": False,
            "duration_ms": 0,
            "denied": True,
        }

    env = {
        key: val for key, val in os.environ.items()
        if key not in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"}
    }
    env["GRAVITAS_SANDBOX_ROOT"] = str(cwd.resolve())
    env["GRAVITAS_NO_NETWORK"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    start = time.monotonic()
    result_fd, result_name = tempfile.mkstemp(prefix="gravitas-adv-result-")
    os.close(result_fd)
    result_path = Path(result_name)
    with ExitStack() as stack:
        stack.callback(lambda: result_path.unlink(missing_ok=True))
        out_f = stack.enter_context(tempfile.TemporaryFile())
        err_f = stack.enter_context(tempfile.TemporaryFile())
        env["GRAVITAS_RESULT_PATH"] = str(result_path)
        proc = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdout=out_f,
            stderr=err_f,
            shell=False,
            start_new_session=(os.name == "posix"),
        )

        def kill_group() -> None:
            if os.name == "posix":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            elif proc.poll() is None:
                proc.kill()

        try:
            rc = proc.wait(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            kill_group()
            proc.wait()
            rc = 124
            timed_out = True
        except BaseException:
            kill_group()
            proc.wait()
            raise

        elapsed_ms = round((time.monotonic() - start) * 1000)
        out_f.seek(0)
        err_f.seek(0)
        raw_out = out_f.read(output_cap + 1)
        raw_err = err_f.read(output_cap + 1)
        combined = raw_out + raw_err
        truncated = len(combined) > output_cap
        capped = combined[:output_cap].decode("utf-8", errors="replace")
        try:
            with result_path.open("rb") as result_f:
                raw_result = result_f.read(output_cap + 1)
        except FileNotFoundError:
            raw_result = b""
        result_truncated = len(raw_result) > output_cap
        result = raw_result[:output_cap].decode("utf-8", errors="replace")

    return {
        "returncode": rc,
        "output": capped,
        "result": result,
        "result_truncated": result_truncated,
        "timed_out": timed_out,
        "truncated": truncated,
        "duration_ms": elapsed_ms,
        "denied": False,
    }


def generate_boundary_cases(seeds: list[Any]) -> list[dict[str, Any]]:
    """Expand seed values into deterministic boundary hypotheses."""
    return expand_cases(seeds)


_SANDBOX_HARNESS = r'''
import builtins
import importlib.util
import json
import os
import pathlib
import socket
import sys
import urllib.request

SANDBOX_ROOT = pathlib.Path(os.environ["GRAVITAS_SANDBOX_ROOT"]).resolve()
_RESULT_PATH = pathlib.Path(os.environ.pop("GRAVITAS_RESULT_PATH"))
_OPEN_PRIVATE_RESULT = builtins.open

def _emit_result(payload):
    with _OPEN_PRIVATE_RESULT(_RESULT_PATH, "w", encoding="utf-8") as result_file:
        result_file.write(json.dumps(payload, separators=(",", ":")))

# --- No-network policy guard (Python-level; documented limit) ---
def _deny_network(*args, **kwargs):
    raise PermissionError("NETWORK_DENIED: network egress blocked by sandbox policy")

socket.socket = _deny_network
socket.create_connection = _deny_network
urllib.request.urlopen = _deny_network

# --- FS write-scope guard (Python-level; documented limit) ---
_orig_open = builtins.open
_WRITE_MODES = set("wxa+")

def _guarded_open(file, mode="r", *args, **kwargs):
    if any(ch in str(mode) for ch in _WRITE_MODES):
        try:
            target = pathlib.Path(os.fspath(file)).resolve()
        except TypeError:
            target = None
        if target is not None and not target.is_relative_to(SANDBOX_ROOT):
            raise PermissionError(f"FS_SCOPE_VIOLATION: write outside sandbox denied ({target})")
    return _orig_open(file, mode, *args, **kwargs)

builtins.open = _guarded_open

def main():
    spec_path = SANDBOX_ROOT / "_adv_spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    target_path = SANDBOX_ROOT / spec["target_relpath"]
    mod_spec = importlib.util.spec_from_file_location("adv_target", target_path)
    module = importlib.util.module_from_spec(mod_spec)
    mod_spec.loader.exec_module(module)

    fn_name = spec["function_name"]
    fn = getattr(module, fn_name, None)
    if not callable(fn):
        _emit_result({"passed": False, "counterexamples": [{"reason": f"missing callable {fn_name}"}]})
        return 1

    kind = spec.get("property_kind", "generic")
    counterexamples = []

    def check(label, condition, detail=""):
        if not condition:
            counterexamples.append({"case": label, "detail": detail})

    try:
        if kind == "normalize":
            for sample in ["  Mixed Case  ", "HELLO", "  a  ", "", "   ", "\tFoo\n"]:
                out = fn(sample)
                check(f"type({sample!r})", isinstance(out, str), f"expected str, got {type(out).__name__}")
                if isinstance(out, str):
                    check(f"strip({sample!r})", out == out.strip(), f"unstripped: {out!r}")
                    check(f"lower({sample!r})", out == out.lower(), f"not lowercase: {out!r}")
                    check(f"idempotent({sample!r})", fn(out) == out, f"not idempotent: {fn(out)!r} != {out!r}")
                    if sample.strip():
                        check(f"nonempty_preserved({sample!r})", len(out) > 0, "collapsed non-empty input to empty")
                        check(f"internal_spaces({sample!r})", (" " not in sample.strip()) or (" " in out),
                              f"internal spaces lost in {out!r}")
        elif kind == "deduplicate":
            for sample in [["b", "a", "b"], ["x", "x"], [], [1, 2, 1]]:
                out = fn(list(sample))
                check(f"type({sample!r})", isinstance(out, list), f"expected list, got {type(out).__name__}")
                if isinstance(out, list):
                    check(f"no_dupes({sample!r})", len(out) == len(set(out)), f"duplicates remain: {out!r}")
                    check(f"sorted_or_unique({sample!r})", out == sorted(set(sample)), f"unexpected order/elements: {out!r}")
                    check(f"idempotent({sample!r})", fn(list(out)) == out, "not idempotent")
        elif kind == "redact":
            sample = {"token": "secret", "name": "Ada"}
            out = fn(dict(sample))
            check("type", isinstance(out, dict), f"expected dict, got {type(out).__name__}")
            if isinstance(out, dict):
                check("redacted_value", out.get("token") == "[redacted]", f"got {out.get('token')!r}")
                check("preserved_non_secret", out.get("name") == "Ada", f"got {out.get('name')!r}")
                check("idempotent", fn(dict(out)) == out, "not idempotent")
        elif kind == "clamp":
            for x in [-100, -3, -1, 0, 1, 50, 100, 150]:
                out = fn(x)
                check(f"type({x})", isinstance(out, (int, float)), f"expected number, got {type(out).__name__}")
                if isinstance(out, (int, float)):
                    check(f"lower_bound({x})", out >= 0, f"below 0: {out}")
                    check(f"idempotent({x})", fn(out) == out, f"not idempotent: {fn(out)} != {out}")
                    if 0 <= x <= 100:
                        check(f"in_range_identity({x})", out == x, f"changed in-range {x} to {out}")
        elif kind == "slug":
            for sample in ["Hello, World!", "  Foo Bar  ", "abc"]:
                out = fn(sample)
                check(f"type({sample!r})", isinstance(out, str), f"expected str, got {type(out).__name__}")
                if isinstance(out, str):
                    check(f"lower({sample!r})", out == out.lower(), f"not lowercase: {out!r}")
                    check(f"no_spaces({sample!r})", " " not in out, f"contains spaces: {out!r}")
                    check(f"no_underscore_for_space({sample!r})", "_" not in out, f"contains underscore: {out!r}")
                    check(f"idempotent({sample!r})", fn(out) == out, f"not idempotent: {fn(out)!r} != {out!r}")
        else:
            for case in spec.get("boundary_cases", []):
                val = case["value"]
                res1 = fn(val)
                res2 = fn(val)
                check(f"deterministic({val!r})", res1 == res2, "non-deterministic output")
    except PermissionError as exc:
        _emit_result({"passed": False, "counterexamples": [{"case": "sandbox_policy", "detail": str(exc)}]})
        return 2
    except Exception as exc:
        counterexamples.append({"case": "unhandled_exception", "detail": f"{type(exc).__name__}: {exc}"})

    _emit_result({"passed": len(counterexamples) == 0, "counterexamples": counterexamples})
    return 0 if not counterexamples else 1

if __name__ == "__main__":
    sys.exit(main())
'''


def adversarial_verify(
    worktree: Path,
    target_relpath: str,
    *,
    function_name: str = "transform",
    property_kind: str = "generic",
    seeds: list[Any] | None = None,
    enabled: bool | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    output_cap: int = DEFAULT_OUTPUT_CAP,
) -> dict[str, Any]:
    """Run opt-in boundary + property checks against a candidate file in a disposable sandbox.

    Default path is unchanged when ``enabled`` is False/unset and
    ``GRAVITAS_ADVERSARIAL_VERIFY`` is not set.
    """
    if not is_enabled(enabled):
        return {
            "status": "SKIPPED",
            "verdict": "SKIPPED",
            "reason": "adversarial verifier is opt-in and disabled by default",
            "caught": False,
            "counterexamples": [],
            "oracle_source": "property",
            "sandbox_limitations": list(SANDBOX_LIMITATIONS),
        }

    worktree = Path(worktree)
    source_file = _inside_worktree(worktree, target_relpath)
    if not source_file.is_file():
        return {
            "status": "FAIL",
            "verdict": "FAIL",
            "reason": f"target file not found: {target_relpath}",
            "caught": True,
            "counterexamples": [{"case": "missing_target", "detail": target_relpath}],
            "oracle_source": "property",
            "sandbox_limitations": list(SANDBOX_LIMITATIONS),
        }

    source_text = source_file.read_text(encoding="utf-8")
    discovered = extract_changed_functions(source_text)
    boundary_cases = generate_boundary_cases(seeds if seeds is not None else ["5", "sample"])

    sandbox_root = create_sandbox_worktree()
    try:
        sandbox_target = _inside_worktree(sandbox_root, target_relpath)
        _copy_regular_file(source_file, sandbox_target)
        harness_path = sandbox_root / "_adv_harness.py"
        harness_path.write_text(_SANDBOX_HARNESS, encoding="utf-8")
        spec_path = sandbox_root / "_adv_spec.json"
        spec_path.write_text(json.dumps({
            "target_relpath": target_relpath,
            "function_name": function_name,
            "property_kind": property_kind,
            "discovered_functions": discovered,
            "boundary_cases": boundary_cases,
        }), encoding="utf-8")

        exec_result = run_sandboxed_process(
            [sys.executable, str(harness_path)],
            cwd=sandbox_root,
            allowed_script=harness_path,
            timeout=timeout,
            output_cap=output_cap,
        )
    finally:
        shutil.rmtree(sandbox_root, ignore_errors=True)

    counterexamples: list[dict[str, Any]] = []
    passed = False
    if exec_result["timed_out"]:
        counterexamples.append({"case": "timeout", "detail": f"exceeded {timeout}s wall-clock limit"})
    elif exec_result["denied"]:
        counterexamples.append({"case": "command_denied", "detail": exec_result["output"]})
    elif exec_result["returncode"] != 0 and not exec_result.get("result", ""):
        counterexamples.append({
            "case": "process_exit",
            "detail": f"sandbox process exited with status {exec_result['returncode']}",
        })
    elif exec_result.get("result_truncated", False):
        counterexamples.append({"case": "harness_output", "detail": "private result exceeded output cap"})
    else:
        try:
            payload = json.loads(exec_result.get("result", ""))
            result_cases = payload.get("counterexamples") if isinstance(payload, dict) else None
            if (not isinstance(payload, dict) or type(payload.get("passed")) is not bool
                    or not isinstance(result_cases, list)
                    or any(not isinstance(item, dict) for item in result_cases)):
                raise ValueError("invalid private result schema")
            counterexamples = result_cases
            if payload["passed"] and counterexamples:
                passed = False
                counterexamples.append({"case": "harness_output", "detail": "pass result included counterexamples"})
            elif payload["passed"] and exec_result["returncode"] != 0:
                passed = False
                counterexamples.append({
                    "case": "process_exit",
                    "detail": f"sandbox process exited with status {exec_result['returncode']}",
                })
            else:
                passed = payload["passed"]
                if not passed and not counterexamples and exec_result["returncode"] != 0:
                    counterexamples.append({
                        "case": "process_exit",
                        "detail": f"sandbox process exited with status {exec_result['returncode']}",
                    })
        except (IndexError, ValueError, TypeError):
            counterexamples.append({"case": "harness_output", "detail": exec_result.get("result", "")[:300]})

    return {
        "status": "PASS" if passed else "FAIL",
        "verdict": "PASS" if passed else "FAIL",
        "caught": not passed,
        "counterexamples": counterexamples,
        "discovered_functions": discovered,
        "duration_ms": exec_result["duration_ms"],
        "timed_out": exec_result["timed_out"],
        "truncated": exec_result["truncated"],
        "output": exec_result["output"],
        "oracle_source": "property",
        "sandbox_limits": {
            "timeout_seconds": timeout,
            "output_cap_bytes": output_cap,
            "fs_scope": "disposable mkdtemp worktree + Python open() guard",
            "no_network": "pinned argv + proxy scrub + Python socket/urllib guard",
        },
        "sandbox_limitations": list(SANDBOX_LIMITATIONS),
    }
