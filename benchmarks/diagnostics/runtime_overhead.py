#!/usr/bin/env python3
"""Collect a reproducible, provider-free runtime baseline on a CI runner."""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
sys.path.insert(0, str(ROOT / "benchmarks" / "runner"))
sys.path.insert(0, str(SCRIPTS))

from benchstats import percentile
from evidence_chain import canonical_json, sha256, verify_chain
from gravitas_context import compile_context
from gravitas_repo import build_index


def summarize_samples(values: list[float]) -> dict:
    if not values or any(value < 0 for value in values):
        raise ValueError("timing samples must be non-empty and non-negative")
    return {
        "samples": len(values),
        "p50_ms": round(percentile(values, 50), 3),
        "p95_ms": round(percentile(values, 95), 3),
        "mean_ms": round(statistics.mean(values), 3),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=15)
    parser.add_argument("--warmups", type=int, default=2)
    parser.add_argument("--large-repo-samples", type=int, default=8)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if not 5 <= args.samples <= 500:
        parser.error("--samples must be between 5 and 500")
    if not 0 <= args.warmups <= 100:
        parser.error("--warmups must be between 0 and 100")
    if not 3 <= args.large_repo_samples <= 100:
        parser.error("--large-repo-samples must be between 3 and 100")
    return args


def measure(operation, samples: int, warmups: int) -> list[float]:
    for _ in range(warmups):
        operation()
    values = []
    for _ in range(samples):
        start = time.perf_counter()
        operation()
        values.append((time.perf_counter() - start) * 1000)
    return values


def checked_process(command: list[str], *, cwd: Path, input_text: str | None = None,
                    env: dict | None = None) -> str:
    result = subprocess.run(
        command, cwd=cwd, input=input_text, text=True, capture_output=True,
        check=False, timeout=60, env=env,
    )
    if result.returncode:
        output = result.stderr or result.stdout
        raise RuntimeError(f"{Path(command[0]).name} exited {result.returncode}: {output[-2000:]}")
    return result.stdout


def make_fixture(parent: Path) -> tuple[Path, Path]:
    root = parent / "fixture"
    (root / "src").mkdir(parents=True)
    for index in range(24):
        (root / "src" / f"module_{index}.py").write_text(
            f"def function_{index}():\n    return {index}\n", encoding="utf-8"
        )
    session = root / ".gravitas" / "sessions" / "baseline"
    session.mkdir(parents=True)
    contract = {
        "task_id": "runtime-overhead-fixture",
        "session_key": "baseline",
        "mode": "implement",
        "objective": "Measure deterministic runtime paths",
        "acceptance_criteria": [{"id": "AC-001", "statement": "Run the no-op diagnostic validator"}],
        "validators": [{"id": "VAL-001", "command": [sys.executable, "-c", "pass"]}],
    }
    (session / "contract.json").write_text(json.dumps(contract), encoding="utf-8")
    (session / "state.json").write_text(
        json.dumps({"phase": "recon", "completed_criteria": [], "pending_criteria": ["AC-001"]}),
        encoding="utf-8",
    )
    (session / "failures.jsonl").write_text("", encoding="utf-8")
    (session / "evidence.jsonl").write_text("", encoding="utf-8")
    checked_process(["git", "init", "-q"], cwd=root)
    checked_process([
        "git", "-c", "user.name=Gravitas diagnostic",
        "-c", "user.email=diagnostic@example.invalid",
        "commit", "--allow-empty", "-m", "baseline fixture",
    ], cwd=root)
    return root, session


def make_ledger(path: Path, event_count: int = 1000) -> None:
    previous = None
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for index in range(event_count):
            entry = {"sequence": index, "source": "diagnostic", "previous_event_hash": previous}
            entry["event_hash"] = sha256(entry)
            handle.write(canonical_json(entry) + "\n")
            previous = entry["event_hash"]


def run_diagnostic(args: argparse.Namespace) -> dict:
    timings = {}
    timings["cli_help_startup"] = summarize_samples(measure(
        lambda: checked_process(
            [sys.executable, str(ROOT / "gravitas_cli.py"), "--help"], cwd=ROOT
        ),
        args.samples, args.warmups,
    ))

    payload = json.dumps({
        "workspacePaths": [str(ROOT)],
        "toolCall": {
            "name": "view_file",
            "args": {"AbsolutePath": str(ROOT / "README.md")},
        },
    })
    def run_pretool() -> None:
        output = checked_process(
            [sys.executable, str(SCRIPTS / "pre_tool.py")],
            cwd=ROOT, input_text=payload,
        )
        decision = json.loads(output).get("decision")
        if decision != "allow":
            raise RuntimeError(f"read-only PreToolUse returned {decision!r}: {output[:500]}")

    timings["pretool_read_decision"] = summarize_samples(
        measure(run_pretool, args.samples, args.warmups)
    )

    with tempfile.TemporaryDirectory(prefix="gravitas-overhead-") as temporary:
        fixture, session = make_fixture(Path(temporary))
        def compile_fixture_context() -> dict:
            return compile_context(
                fixture, session, ["src/module_0.py"], "target", 12000, 3000
            )

        guard_payload = json.dumps({
            "tool": "view_file",
            "args": {"AbsolutePath": str(fixture / "src" / "module_0.py")},
            "workspace_roots": [str(fixture)],
            "host": "antigravity",
        })
        def run_guard() -> None:
            output = checked_process(
                [sys.executable, str(ROOT / "gravitas_cli.py"), "guard",
                 "--envelope", guard_payload,
                 "--contract", str(session / "contract.json")],
                cwd=fixture,
            )
            if json.loads(output).get("decision") != "allow":
                raise RuntimeError(f"read-only guard decision failed: {output[:500]}")

        timings["guard_read_decision"] = summarize_samples(
            measure(run_guard, args.samples, args.warmups)
        )

        home = Path(temporary) / "diagnostic-home"
        home.mkdir()
        validator_env = os.environ.copy()
        validator_env["HOME"] = str(home)
        validator_env["USERPROFILE"] = str(home)
        validator_sessions = []
        for index in range(args.samples + args.warmups):
            trial = fixture / ".gravitas" / "sessions" / f"validator-{index:03d}"
            shutil.copytree(session, trial)
            trial_contract_path = trial / "contract.json"
            trial_contract = json.loads(trial_contract_path.read_text(encoding="utf-8"))
            trial_contract["session_key"] = trial.name
            trial_contract_path.write_text(json.dumps(trial_contract), encoding="utf-8")
            validator_sessions.append(trial)
        session_iterator = iter(validator_sessions)
        def run_noop_validator() -> None:
            trial = next(session_iterator)
            output = checked_process(
                [sys.executable, str(SCRIPTS / "validator_runner.py"),
                 "--session-dir", str(trial), "--validator-id", "VAL-001",
                 "--criterion-id", "AC-001", "--cwd", str(fixture),
                 "--", sys.executable, "-c", "pass"],
                cwd=fixture, env=validator_env,
            )
            if json.loads(output).get("verdict") != "PASS":
                raise RuntimeError(f"no-op validator did not PASS: {output[:500]}")

        timings["noop_validator"] = summarize_samples(
            measure(run_noop_validator, args.samples, args.warmups)
        )

        context_result = compile_fixture_context()
        if context_result.get("status") != "ok":
            raise RuntimeError(
                f"fixture context compilation is incomplete: {context_result.get('missing_mandatory')}"
            )
        timings["warm_context_compile"] = summarize_samples(measure(
            compile_fixture_context, args.samples, args.warmups
        ))

        ledger = Path(temporary) / "evidence-1000.jsonl"
        make_ledger(ledger)
        valid, reason = verify_chain(ledger)
        if not valid:
            raise RuntimeError(f"synthetic ledger is invalid: {reason}")
        timings["verify_1000_event_ledger"] = summarize_samples(measure(
            lambda: verify_chain(ledger), args.samples, args.warmups
        ))

        tracemalloc.start()
        compile_fixture_context()
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

    index = build_index(ROOT)
    if not index.get("files"):
        raise RuntimeError("repository index returned no source files")
    timings["full_repository_index"] = summarize_samples(measure(
        lambda: build_index(ROOT), args.large_repo_samples, min(args.warmups, 1)
    ))

    revision = checked_process(["git", "rev-parse", "HEAD"], cwd=ROOT).strip()
    return {
        "schema_version": 1,
        "captured_at_utc": datetime.now(timezone.utc).isoformat(),
        "revision": revision,
        "environment": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "logical_cpu_count": os.cpu_count(),
            "runner": os.environ.get("RUNNER_NAME", "local or unspecified"),
        },
        "method": {
            "provider_calls": 0,
            "samples_per_metric": args.samples,
            "warmups": args.warmups,
            "repository_index_samples": args.large_repo_samples,
            "ledger_events": 1000,
            "fixture_source_files": 24,
            "guard_action": "read-only view_file policy decision",
            "validator_command": "no-op; includes runner startup, snapshot checks, and evidence append",
            "context_status": context_result.get("status"),
            "peak_context_compile_bytes": peak_bytes,
            "timing_unit": "milliseconds",
            "percentiles": "linear interpolation",
        },
        "metrics": timings,
        "limits": [
            "CI runner measurements are diagnostic, not paired task-quality evaluation.",
            "Validator latency uses a no-op command; real task validators have different costs.",
            "This baseline does not measure live Antigravity or OpenCode host overhead or cross-runner variance.",
            "Full repository indexing is cold per sample; context compilation reuses a fixture index.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    report = json.dumps(run_diagnostic(args), indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report, encoding="utf-8")
    print(report, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
