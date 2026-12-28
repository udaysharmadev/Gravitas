#!/usr/bin/env python3
"""Context pressure management and durable session summaries.

- :func:`elide_output`: deterministically shrink oversized tool output.
  Keeps the head and tail, preserves error/failure lines verbatim, and
  reports exactly what was dropped (line counts + digest). Critical
  identifiers are never paraphrased -- they are either kept or the drop
  is declared.
- :func:`summarize_session`: rebuild criterion states from the contract and
  verified evidence ledger, plus durable state and failure records. Every
  structured field from the recovery contract is
  present; free-text values are quoted verbatim (truncated, never
  rewritten).
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

KEEP_PATTERN = re.compile(
    r"(?i)\b(error|fail|exception|traceback|assert|panic|fatal|denied|violation)\b|"
    r"^\s*(PASS|FAIL|ok|not ok|VERDICT)")


def estimate_tokens(value: object) -> int:
    """Rough JSON UTF-8 byte/4 estimate; actual model tokenization varies."""
    encoded = (json.dumps(value, indent=2) + "\n").encode("utf-8")
    return (len(encoded) + 3) // 4


DEFAULT_BUDGET_SPLIT = {"retrieval": 0.50, "evidence": 0.25, "history": 0.25}


def _normalize_budget_split(budget_split: dict[str, int] | None, input_budget: int) -> dict[str, int]:
    """Resolve explicit token allocations for retrieval, evidence, and history."""
    if budget_split is None:
        evidence = max(1, int(input_budget * DEFAULT_BUDGET_SPLIT["evidence"]))
        history = max(1, int(input_budget * DEFAULT_BUDGET_SPLIT["history"]))
        retrieval = max(1, input_budget - evidence - history)
        return {"retrieval": retrieval, "evidence": evidence, "history": history}
    if not isinstance(budget_split, dict) or set(budget_split) != {"retrieval", "evidence", "history"}:
        raise ValueError("budget_split must define retrieval, evidence, and history token budgets")
    normalized = {}
    for key, value in budget_split.items():
        if type(value) is not int or value < 0:
            raise ValueError(f"budget_split[{key!r}] must be a non-negative integer")
        normalized[key] = value
    if sum(normalized.values()) > input_budget:
        raise ValueError("budget_split allocations exceed input_budget")
    return normalized


def _elide_text_to_tokens(text: str, token_budget: int, *, min_lines: int = 12) -> tuple[str, dict]:
    """Deterministically shrink text with elide_output() until it fits token_budget."""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if estimate_tokens(text) <= token_budget:
        return text, {"elided": False, "dropped_lines": 0, "sha256": digest}
    lines = text.splitlines()
    budget_lines = min(len(lines), max(min_lines, 60))
    chosen = elide_output(text, budget_lines=budget_lines, head_lines=max(4, budget_lines // 3))
    while estimate_tokens(chosen["text"]) > token_budget and budget_lines > 4:
        budget_lines = max(4, budget_lines // 2)
        chosen = elide_output(text, budget_lines=budget_lines, head_lines=max(2, budget_lines // 3))
    if estimate_tokens(chosen["text"]) <= token_budget:
        return chosen["text"], chosen

    # Fallback when KEEP_PATTERN preserves too many error lines for the token budget.
    keep = min(len(lines), 16)
    while keep >= 2:
        head_count = max(1, keep // 3)
        tail_count = max(1, keep - head_count)
        dropped = max(0, len(lines) - (head_count + tail_count))
        banner = f"[... elided {dropped} lines (sha256 of full output: {digest[:16]}) ...]"
        candidate = "\n".join(lines[:head_count] + ([banner] if dropped else []) + lines[-tail_count:])
        if estimate_tokens(candidate) <= token_budget:
            return candidate, {"text": candidate, "elided": True, "dropped_lines": dropped, "sha256": digest}
        keep //= 2

    banner = f"[... elided {len(lines)} lines (sha256 of full output: {digest[:16]}) ...]"
    return banner, {"text": banner, "elided": True, "dropped_lines": len(lines), "sha256": digest}


def compile_context(root: Path, session_dir: Path, changed: list[str], depth: str,
                    input_budget: int, output_budget: int, *,
                    instruction_paths: list[str] | None = None,
                    disclosure: bool = False,
                    disclosure_lines: int = 40,
                    symptom: str = "",
                    budget_split: dict[str, int] | None = None) -> dict:
    """Compile mandatory recovery context and ranked source within an estimated budget."""
    from impact_graph import _normalize_changed
    from gravitas_repo import _line_window, context_for, get_index

    if type(input_budget) is not int or input_budget <= 0 or type(output_budget) is not int or output_budget <= 0:
        raise ValueError("input and output budgets must be positive integers")
    if depth not in ("target", "dependency", "subsystem"):
        raise ValueError("unknown context depth")
    if not isinstance(changed, list) or not changed or any(not isinstance(item, str) or not item for item in changed):
        raise ValueError("changed files must be a non-empty list of paths")
    if instruction_paths is None:
        instruction_paths = []
    if not isinstance(instruction_paths, list) or any(not isinstance(item, str) or not item for item in instruction_paths):
        raise ValueError("instruction paths must be non-empty strings")
    if type(disclosure_lines) is not int or disclosure_lines <= 0:
        raise ValueError("disclosure_lines must be a positive integer")
    if not isinstance(symptom, str):
        raise ValueError("symptom must be a string")
    if budget_split is not None:
        _normalize_budget_split(budget_split, input_budget)
    root = Path(root).resolve()
    session = Path(session_dir).resolve()
    if not session.is_relative_to(root) or not (session / "contract.json").is_file():
        raise ValueError("session contract must be inside the workspace")
    for name in ("contract.json", "state.json", "failures.jsonl", "evidence.jsonl"):
        if not (session / name).resolve().is_relative_to(session):
            raise ValueError(f"session file {name} escapes the session directory")
    def bounded_bytes(path: Path, limit: int) -> bytes:
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
        if len(data) > limit:
            raise ValueError(f"{path.name} exceeds {limit} bytes")
        return data

    provenance_sources = []

    def add_provenance(kind: str, path: str, data: bytes | None = None, *,
                       status: str = "included", reason: str | None = None,
                       **details) -> dict:
        entry = {"kind": kind, "path": path, "status": status,
                 "sha256": hashlib.sha256(data).hexdigest() if data is not None else None,
                 "byte_length": len(data) if data is not None else None}
        if reason:
            entry["reason"] = reason
        entry.update({key: value for key, value in details.items() if value is not None})
        provenance_sources.append(entry)
        return entry

    contract_path = session / "contract.json"
    contract_bytes = bounded_bytes(contract_path, 4_000_000)
    contract = json.loads(contract_bytes.decode("utf-8"))
    if not isinstance(contract, dict):
        raise ValueError("session contract must be an object")
    add_provenance("contract", contract_path.relative_to(root).as_posix(), contract_bytes)
    recovery, unavailable_recovery = {}, []
    recovery_bytes = {}
    parsed_state = None
    for name in ("state.json", "failures.jsonl", "evidence.jsonl"):
        path = session / name
        try:
            data = bounded_bytes(path, 4_000_000)
            text = data.decode("utf-8")
            if name == "state.json":
                candidate = json.loads(text)
                if not isinstance(candidate, dict):
                    raise ValueError("session state must be an object")
                parsed_state = candidate
            recovery_bytes[name] = data
            recovery[name] = text
            add_provenance("recovery", path.relative_to(root).as_posix(), data)
        except (OSError, ValueError, UnicodeError) as error:
            recovery[name] = None
            unavailable_recovery.append(f"{name} unavailable: {error}")
            add_provenance("recovery", path.relative_to(root).as_posix(),
                           status="unavailable", reason=str(error))
    try:
        with tempfile.TemporaryFile() as output:
            diff = subprocess.run(["git", "diff", "--no-ext-diff", "--no-textconv", "--no-color", "HEAD", "--"],
                                  cwd=root, stdout=output, stderr=subprocess.DEVNULL, timeout=30, check=False)
            output.seek(0)
            data = output.read(4_000_001)
        available = diff.returncode == 0 and len(data) <= 4_000_000
        diff_text = data.decode("utf-8") if available else None
        if available:
            add_provenance("git_diff", "git diff HEAD", data)
        else:
            reason = "git diff command failed" if diff.returncode != 0 else "git diff exceeds 4000000 bytes"
            add_provenance("git_diff", "git diff HEAD", status="unavailable", reason=reason)
        git_diff_entry = {"available": available,
                          "text": diff_text,
                          "scope": "tracked changes against HEAD; untracked files excluded"}
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        add_provenance("git_diff", "git diff HEAD", status="unavailable",
                       reason="git diff could not be captured")
        git_diff_entry = {"available": False, "text": None,
                          "scope": "tracked changes against HEAD; untracked files excluded"}
    targets, missing_targets = [], []
    for raw in dict.fromkeys(changed):
        try:
            relative = _normalize_changed(root, raw)
        except (OSError, RuntimeError):
            relative = None
        if relative is None:
            missing_targets.append(raw)
            add_provenance("changed_target", raw, status="unavailable",
                           reason="target is missing or outside the workspace")
        elif relative not in targets:
            targets.append(relative)
    # Include applicable repository instructions even when they are untracked
    # and thus absent from the diff or source index. Explicit references can
    # identify task-specific skills without guessing which host skills apply.
    instruction_names = {"AGENTS.md": False, "SECURITY.md": False}
    missing_instructions = []
    for raw in [*changed, *targets]:
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = root / candidate
        candidate = Path(os.path.abspath(candidate))
        try:
            parent = candidate.parent.relative_to(root)
        except ValueError:
            continue
        for directory in (Path(), *[Path(*parent.parts[:i]) for i in range(1, len(parent.parts) + 1)]):
            instruction_names[(directory / "AGENTS.md").as_posix()] = False
    for raw in instruction_paths:
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = root / candidate
        try:
            relative = Path(os.path.abspath(candidate)).relative_to(root).as_posix()
        except ValueError:
            missing_instructions.append(f"{raw}: instruction is outside workspace")
            add_provenance("instruction", raw, status="unavailable",
                           reason="instruction is outside workspace")
            continue
        instruction_names[relative] = True
    instructions, instruction_files = [], {}
    for relative in sorted(instruction_names, key=lambda item: (len(Path(item).parts), item)):
        path = root / relative
        try:
            try:
                path.lstat()
            except FileNotFoundError:
                if instruction_names[relative]:
                    raise ValueError("instruction is missing")
                continue
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(root) or not resolved.is_file():
                raise ValueError("instruction is unavailable or outside workspace")
            if resolved in instruction_files:
                instruction_files[resolved]["aliases"].append(relative)
                continue
            if resolved.stat().st_size > 1_000_000:
                raise ValueError("instruction exceeds one megabyte")
            with resolved.open("rb") as handle:
                data = handle.read(1_000_001)
            if len(data) > 1_000_000:
                raise ValueError("instruction exceeds one megabyte")
            entry = {"path": relative, "aliases": [], "sha256": hashlib.sha256(data).hexdigest(),
                     "content": data.decode("utf-8")}
            instructions.append(entry)
            instruction_files[resolved] = entry
            add_provenance("instruction", relative, data, aliases=entry["aliases"])
        except (OSError, ValueError, UnicodeError, RuntimeError) as error:
            missing_instructions.append(f"{relative}: {error}")
            add_provenance("instruction", relative, status="unavailable", reason=str(error))
    index = get_index(root)
    ranked = (context_for(index, targets, depth, symptom=symptom)
              if symptom.strip() else context_for(index, targets, depth))
    ranked["index_limitations"] = index.get("limitations", [])
    index_bytes = json.dumps(index, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False).encode("utf-8")
    index_source = add_provenance("retrieval_index", ".gravitas/repo-index.json",
                                  index_bytes, representation="canonical JSON of the in-memory index")
    configs = (sorted({path for target in targets
                       for path in index.get("files", {}).get(target, {}).get("configured_by", [])})
               if depth in ("dependency", "subsystem") else [])
    for path in configs:
        ranked["reasons"][path] = sorted(set(ranked["reasons"].get(path, [])) | {"configures-target"})

    if budget_split is not None:
        resolved_split = _normalize_budget_split(budget_split, input_budget)
    elif disclosure:
        core_overhead = estimate_tokens({
            "contract": contract,
            "instructions": instructions,
            "state": recovery.get("state.json"),
            "provenance_sources": provenance_sources,
            "retrieval": {"depth": depth, "index_sha256": index_source["sha256"]},
        })
        remaining_after_core = max(64, input_budget - core_overhead)
        resolved_split = _normalize_budget_split(None, remaining_after_core)
    else:
        resolved_split = None

    if not unavailable_recovery:
        def jsonl_snapshot(name: str) -> list:
            entries = []
            for line in recovery[name].splitlines():
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            return entries

        summary_budget = (
            max(128, (resolved_split["evidence"] + resolved_split["history"]) // 2)
            if resolved_split is not None
            else None
        )
        summary = summarize_session(session, snapshot={
            "contract": contract,
            "state": parsed_state,
            "failures": jsonl_snapshot("failures.jsonl"),
            "evidence": jsonl_snapshot("evidence.jsonl"),
            "evidence_bytes": recovery_bytes["evidence.jsonl"],
        }, max_tokens=summary_budget)
    else:
        summary = {"evidence_integrity": {"valid": False, "reason": "recovery files unavailable"}}
    summary_bytes = json.dumps(summary, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=False).encode("utf-8")
    add_provenance("derived", "session summary", summary_bytes,
                   status="included" if not unavailable_recovery else "incomplete",
                   derived_from=[(session / name).relative_to(root).as_posix()
                                 for name in ("contract.json", "state.json", "failures.jsonl", "evidence.jsonl")])
    mandatory = {
        "contract": contract,
        "summary": summary,
        **recovery,
        "git_diff": git_diff_entry,
        "instructions": instructions,
    }
    truncated_paths = ranked.get("omitted_files", [])
    truncated_but_selected = sorted(set(truncated_paths).intersection(configs))
    missing_mandatory = list(unavailable_recovery)
    if not mandatory["summary"]["evidence_integrity"]["valid"]:
        missing_mandatory.append("evidence integrity: " + mandatory["summary"]["evidence_integrity"]["reason"])
    if not mandatory["git_diff"]["available"]:
        missing_mandatory.append("git diff against HEAD unavailable")
    missing_mandatory.extend(missing_instructions)
    budget_meta = {"input_tokens": input_budget, "output_tokens": output_budget,
                   "estimator": "JSON UTF-8 bytes divided by four; model tokenization varies",
                   "estimated_input_tokens": 0}
    if resolved_split is not None:
        # Apply per-bucket graceful degradation for non-contract history/evidence
        # while always retaining the contract and core summary verbatim.
        evidence_elided = False
        history_elided = False
        if mandatory.get("evidence.jsonl"):
            shrunk_ev, ev_info = _elide_text_to_tokens(mandatory["evidence.jsonl"], max(64, resolved_split["evidence"] // 2))
            if ev_info["elided"]:
                mandatory["evidence.jsonl"] = shrunk_ev
                evidence_elided = True
        if mandatory.get("failures.jsonl"):
            shrunk_fail, fail_info = _elide_text_to_tokens(mandatory["failures.jsonl"], max(64, resolved_split["history"] // 4))
            if fail_info["elided"]:
                mandatory["failures.jsonl"] = shrunk_fail
                history_elided = True
        if mandatory.get("git_diff", {}).get("available") and mandatory["git_diff"].get("text"):
            diff_budget = max(64, resolved_split["history"] // 4)
            shrunk_diff, diff_info = _elide_text_to_tokens(mandatory["git_diff"]["text"], diff_budget)
            if diff_info["elided"]:
                mandatory["git_diff"]["text"] = shrunk_diff
                mandatory["git_diff"]["elided"] = True
                history_elided = True
        budget_meta["split"] = {
            "allocated": resolved_split,
            "evidence_elided": evidence_elided,
            "history_elided": history_elided,
        }

    result = {"mandatory": mandatory, "files": [], "omitted": [], "missing_targets": missing_targets,
              "retrieval": {"depth": depth, "index_sha256": index_source["sha256"],
                            "truncated_paths": ranked.get("omitted_files", []),
                            "index_limitations": index.get("limitations", []),
                            "limitations": ["Host-level instructions and active skill selection are not discoverable; provide relevant workspace files explicitly."]},
              "provenance": {"schema_version": 1, "hash": "sha256",
                             "snapshot": "Sources are captured individually; this is not an atomic filesystem snapshot.",
                             "sources": provenance_sources,
                             "truncations": {"retrieval_paths": truncated_paths,
                                             "selected_via_config": truncated_but_selected,
                                             "index_limitations": index.get("limitations", [])}},
              "missing_mandatory": missing_mandatory,
              "budget": budget_meta, "status": "ok", "next_action": None}
    for relative in truncated_paths:
        if relative in configs:
            continue
        result["omitted"].append({"path": relative, "reason": "retrieval file limit"})
        add_provenance("retrieved_file", relative, status="omitted", reason="retrieval file limit")

    def source(relative: str, required: bool) -> tuple[dict, bytes]:
        path = (root / relative).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("source is unavailable or outside workspace")
        if path.stat().st_size > 1_000_000:
            raise ValueError("source exceeds one megabyte")
        with path.open("rb") as handle:
            data = handle.read(1_000_001)
        if len(data) > 1_000_000:
            raise ValueError("source exceeds one megabyte")
        item = {"path": relative, "required": required, "sha256": hashlib.sha256(data).hexdigest(),
                "reasons": ["changed-target"] if required else ranked.get("reasons", {}).get(relative, [])}
        if path in instruction_files:
            if item["sha256"] != instruction_files[path]["sha256"]:
                raise ValueError("instruction changed during compilation")
            item["content_ref"] = instruction_files[path]["path"]
        else:
            content_text = data.decode("utf-8")
            if disclosure and not required:
                lines = content_text.splitlines()
                win_start, win_end = (1, min(len(lines), disclosure_lines))
                if symptom.strip() and lines:
                    win_start, win_end = _line_window(lines, symptom, disclosure_lines)
                if win_start > 1 and win_end >= win_start:
                    window_text = "\n".join(lines[win_start - 1 : win_end])
                    remaining_after = max(0, len(lines) - win_end)
                    before_note = f"... ({win_start - 1} earlier lines; ask for lines 1..{win_start - 1})"
                    after_note = f"... ({remaining_after} later lines; ask for continuation_token or lines {win_end + 1}..{len(lines)})"
                    parts = [before_note, window_text] + ([after_note] if remaining_after else [])
                    item["content"] = "\n".join(parts)
                    item["disclosure"] = {
                        "mode": "scout_window",
                        "start_line": win_start,
                        "end_line": win_end,
                        "total_lines": len(lines),
                        "has_more": True,
                        "continuation_token": f"lines:{win_start}-{win_end}:{item['sha256'][:12]}",
                    }
                else:
                    disclosed = disclose_output(content_text, chunk=1, chunk_lines=disclosure_lines)
                    item["content"] = disclosed["text"]
                    if disclosed["has_more"]:
                        item["disclosure"] = {
                            "chunk": disclosed["chunk"],
                            "total_chunks": disclosed["total_chunks"],
                            "has_more": disclosed["has_more"],
                            "next_chunk": disclosed["next_chunk"],
                            "continuation_token": disclosed["continuation_token"],
                        }
            else:
                item["content"] = content_text
        return item, data

    retrieved_provenance = {}

    for relative in targets:
        try:
            item, data = source(relative, True)
            result["files"].append(item)
            retrieved_provenance[relative] = add_provenance(
                "retrieved_file", relative, data,
                status="referenced" if "content_ref" in item else "included",
                content_ref=item.get("content_ref"))
        except (OSError, ValueError, UnicodeError, RuntimeError) as error:
            result["missing_targets"].append(f"{relative}: {error}")
            retrieved_provenance[relative] = add_provenance(
                "retrieved_file", relative, status="unavailable", reason=str(error))
    # Prioritize higher-reason retrieved files before low-reason config files
    # so budget trimming drops lowest-reason items first.
    for relative in dict.fromkeys([*ranked["files"], *configs]):
        if relative in targets:
            continue
        try:
            item, data = source(relative, False)
        except (OSError, ValueError, UnicodeError, RuntimeError) as error:
            result["omitted"].append({"path": relative, "reason": str(error)})
            retrieved_provenance[relative] = add_provenance(
                "retrieved_file", relative, status="unavailable", reason=str(error))
            continue
        if "content_ref" in item:
            retrieved_provenance[relative] = add_provenance(
                "retrieved_file", relative, data, status="referenced",
                reason="content is supplied through a mandatory instruction",
                content_ref=item["content_ref"])
            continue
        result["files"].append(item)
        retrieved_provenance[relative] = add_provenance("retrieved_file", relative, data)
        if estimate_tokens(result) > input_budget:
            result["files"].pop()
            result["omitted"].append({"path": relative, "reason": "input budget", "sha256": item["sha256"]})
            retrieved_provenance[relative].update({"status": "omitted", "reason": "input budget"})
    if disclosure:
        result["task_reminder"] = {
            "objective": summary.get("objective"),
            "mode": summary.get("mode"),
            "phase": summary.get("phase"),
            "criteria": summary.get("acceptance_criteria", []),
            "constraints": summary.get("allowed_scope", []),
            "next_action": summary.get("next_action"),
        }
    if result["missing_targets"] or result["missing_mandatory"]:
        result["status"] = "incomplete"
        result["next_action"] = "Resolve missing mandatory context before relying on this compilation."
    for _ in range(3):
        result["budget"]["estimated_input_tokens"] = estimate_tokens(result)
    while (result["budget"]["estimated_input_tokens"] > input_budget
           and any(not item["required"] for item in result["files"])):
        item = next(item for item in reversed(result["files"]) if not item["required"])
        result["files"].remove(item)
        result["omitted"].append({"path": item["path"], "reason": "input budget", "sha256": item["sha256"]})
        retrieved_provenance[item["path"]].update({"status": "omitted", "reason": "input budget"})
        for _ in range(3):
            result["budget"]["estimated_input_tokens"] = estimate_tokens(result)
    if result["budget"]["estimated_input_tokens"] > input_budget:
        result["status"] = "budget_conflict"
        result["next_action"] = "Split the task or increase the input budget; mandatory context is retained."
        for _ in range(3):
            result["budget"]["estimated_input_tokens"] = estimate_tokens(result)
    result["provenance"]["sources"] = sorted(
        provenance_sources, key=lambda item: (item["kind"], item["path"]))
    if resolved_split is not None:
        budget_meta["split"]["observed"] = {
            "evidence": estimate_tokens(mandatory.get("evidence.jsonl") or ""),
            "history": estimate_tokens({"state": mandatory.get("state.json"),
                                        "failures": mandatory.get("failures.jsonl"),
                                        "git_diff": mandatory.get("git_diff")}),
            "retrieval": estimate_tokens(result["files"]),
        }
    for _ in range(3):
        result["budget"]["estimated_input_tokens"] = estimate_tokens(result)
    return result


def elide_output(text: str, *, budget_lines: int = 60,
                 head_lines: int = 20) -> dict:
    """Shrink text to a line budget deterministically.

    Returns {"text": ..., "elided": bool, "dropped_lines": int,
    "kept_lines": int, "sha256": ...}. When nothing is dropped, text is
    returned unchanged with elided=False.
    """
    lines = text.splitlines()
    if len(lines) <= budget_lines:
        return {"text": text, "elided": False, "dropped_lines": 0,
                "kept_lines": len(lines),
                "sha256": hashlib.sha256(text.encode()).hexdigest()}
    tail_lines = max(budget_lines - head_lines, 10)
    head, tail = lines[:head_lines], lines[-tail_lines:]
    middle = lines[head_lines: len(lines) - tail_lines]
    kept_errors = [line for line in middle if KEEP_PATTERN.search(line)]
    dropped = len(middle) - len(kept_errors)
    banner = (f"[... elided {dropped} lines "
              f"(sha256 of full output: {hashlib.sha256(text.encode()).hexdigest()[:16]}) ...]")
    kept = head + ([banner] if dropped else []) + kept_errors + tail
    shrunk = "\n".join(kept)
    return {"text": shrunk, "elided": True, "dropped_lines": dropped,
            "kept_lines": len(kept),
            "sha256": hashlib.sha256(text.encode()).hexdigest()}


def disclose_output(text: str, *, chunk: int = 1, chunk_lines: int = 60) -> dict:
    """Return a bounded chunk of text with a deterministic continuation marker."""
    if type(chunk) is not int or chunk < 1:
        raise ValueError("chunk must be a positive integer")
    if type(chunk_lines) is not int or chunk_lines < 1:
        raise ValueError("chunk_lines must be a positive integer")

    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    lines = text.splitlines()
    total_chunks = max(1, (len(lines) + chunk_lines - 1) // chunk_lines)
    if chunk > total_chunks:
        raise ValueError(f"chunk {chunk} out of range (1..{total_chunks})")

    start = (chunk - 1) * chunk_lines
    end = chunk * chunk_lines
    slice_lines = lines[start:end]
    remaining = max(0, len(lines) - end)
    output_lines = list(slice_lines)
    if remaining > 0:
        output_lines.append(f"... ({remaining} more lines, ask for chunk {chunk + 1})")

    return {
        "text": "\n".join(output_lines),
        "chunk": chunk,
        "total_chunks": total_chunks,
        "kept_lines": len(slice_lines),
        "remaining_lines": remaining,
        "has_more": remaining > 0,
        "next_chunk": chunk + 1 if remaining > 0 else None,
        "continuation_token": f"chunk:{chunk + 1}:{digest[:12]}" if remaining > 0 else None,
        "sha256": digest,
    }


def disclose_file(
    root: Path,
    relative: str,
    *,
    symbol: str | None = None,
    start_line: int | None = None,
    end_line: int | None = None,
    chunk: int = 1,
    chunk_lines: int = 60,
    continuation_token: str | None = None,
) -> dict:
    """Disclose a symbol, line range, or continuation token from a workspace file."""
    root_resolved = Path(root).resolve()
    target = (root_resolved / relative).resolve()
    if not target.is_relative_to(root_resolved) or not target.is_file():
        raise ValueError("file is unavailable or outside workspace")
    with target.open("rb") as handle:
        data = handle.read(1_000_001)
    if len(data) > 1_000_000:
        raise ValueError("file exceeds one megabyte")
    text = data.decode("utf-8")
    file_digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    lines = text.splitlines()

    if continuation_token is not None:
        chunk_match = re.fullmatch(r"chunk:(\d+):([0-9a-f]{12})", continuation_token)
        lines_match = re.fullmatch(r"lines:(\d+)-(\d+):([0-9a-f]{12})", continuation_token)
        range_match = re.fullmatch(r"range:(\d+)-(\d+):([0-9a-f]{12})", continuation_token)
        if range_match:
            if range_match.group(3) != file_digest[:12]:
                raise ValueError("continuation_token does not match current file content; re-read from start")
            start_line, end_line = map(int, range_match.groups()[:2])
            symbol, chunk = None, 1
        elif chunk_match:
            token_chunk, token_digest = int(chunk_match.group(1)), chunk_match.group(2)
            if token_digest != file_digest[:12]:
                raise ValueError("continuation_token does not match current file content; re-read from start")
            chunk = token_chunk
        elif lines_match:
            prev_start, prev_end, token_digest = int(lines_match.group(1)), int(lines_match.group(2)), lines_match.group(3)
            if token_digest != file_digest[:12]:
                raise ValueError("continuation_token does not match current file content; re-read from start")
            if prev_end < len(lines):
                start_line = prev_end + 1
                end_line = len(lines)
            elif prev_start > 1:
                start_line = 1
                end_line = prev_start - 1
            else:
                raise ValueError("continuation_token has no remaining lines")
        else:
            raise ValueError("invalid continuation_token format")

    if symbol is not None:
        if target.suffix != ".py":
            raise ValueError("symbol disclosure is only supported for Python files")
        tree = ast.parse(text)
        match = next(
            (
                node
                for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and node.name == symbol
            ),
            None,
        )
        if match is None:
            raise ValueError(f"symbol not found: {symbol}")
        start_line = match.lineno
        end_line = match.end_lineno or match.lineno

    if start_line is not None or end_line is not None:
        s_line = 1 if start_line is None else start_line
        e_line = len(lines) if end_line is None else end_line
        if s_line < 1 or e_line < s_line:
            raise ValueError("invalid line range")
        selected = "\n".join(lines[s_line - 1 : e_line])
    else:
        s_line, e_line = 1, len(lines)
        selected = text

    disclosed = disclose_output(selected, chunk=chunk, chunk_lines=chunk_lines)
    if disclosed["has_more"] and (start_line is not None or end_line is not None):
        next_line = s_line + chunk * chunk_lines
        disclosed["continuation_token"] = f"range:{next_line}-{min(e_line, len(lines))}:{file_digest[:12]}"
    disclosed.update(
        {
            "path": target.relative_to(root_resolved).as_posix(),
            "symbol": symbol,
            "start_line": s_line,
            "end_line": min(e_line, len(lines)),
            "total_lines": len(lines),
        }
    )
    return disclosed


def task_state_reminder(session_dir: Path, *, snapshot: dict | None = None) -> dict:
    """Return a compact durable task-state reminder from summarize_session()."""
    summary = summarize_session(session_dir, snapshot=snapshot)
    return {
        "objective": summary.get("objective"),
        "mode": summary.get("mode"),
        "phase": summary.get("phase"),
        "criteria": summary.get("acceptance_criteria", []),
        "constraints": summary.get("allowed_scope", []),
        "next_action": summary.get("next_action"),
    }


def _read_json(path: Path, default):
    if not path.exists():
        return default
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else default
    except (OSError, ValueError):
        return default


def _parse_jsonl(raw: bytes) -> list:
    entries = []
    for line in raw.splitlines():
        try:
            entry = json.loads(line)
        except (UnicodeError, json.JSONDecodeError):
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def _read_jsonl(path: Path) -> list:
    try:
        return _parse_jsonl(path.read_bytes())
    except OSError:
        return []


def _truncate(value: object, limit: int = 500) -> object:
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + f" [... truncated {len(value) - limit} chars]"
    return value


def summarize_session(session_dir: Path, *, snapshot: dict | None = None,
                      max_tokens: int | None = None) -> dict:
    """Build the durable compact state for handoff or resume.

    Fields: objective, mode, acceptance criteria + statuses, allowed
    scope, phase, files inspected/modified, findings, decisions, failed
    approaches + root causes, validators executed, latest evidence,
    unresolved risks, next action. Verbatim values only. When ``max_tokens``
    is provided, lowest-priority history fields degrade gracefully while
    retaining the contract objective, criteria, scope, and next action.
    """
    if max_tokens is not None and (type(max_tokens) is not int or max_tokens <= 0):
        raise ValueError("max_tokens must be a positive integer")
    session_dir = Path(session_dir)
    if snapshot is None:
        contract = _read_json(session_dir / "contract.json", {})
        state = _read_json(session_dir / "state.json", {})
        try:
            evidence_bytes = (session_dir / "evidence.jsonl").read_bytes()
        except OSError:
            evidence_bytes = None
        evidence = _parse_jsonl(evidence_bytes or b"")
        failures = _read_jsonl(session_dir / "failures.jsonl")
    else:
        contract = snapshot["contract"]
        state = snapshot["state"]
        evidence = snapshot["evidence"]
        evidence_bytes = snapshot["evidence_bytes"]
        failures = snapshot["failures"]

    from evidence_chain import active_failures, resolution_records, verify_with_anchor
    from gravitas_evidence import criterion_states

    if evidence_bytes is None or not (session_dir / "evidence.jsonl").is_file():
        evidence_valid, evidence_reason = False, "evidence ledger is missing or unreadable"
    elif session_dir.name.startswith("opencode-"):
        # The directory contains only a hash of the OpenCode session ID;
        # without the original ID its separate completion log cannot be
        # filtered reliably, so recovery must not declare a fresh PASS.
        evidence_valid, evidence_reason = False, "OpenCode completion identity unavailable during recovery"
    else:
        evidence_valid, evidence_reason = verify_with_anchor(session_dir)
        if evidence_valid:
            try:
                current_evidence = (session_dir / "evidence.jsonl").read_bytes()
            except OSError as error:
                evidence_valid, evidence_reason = False, f"evidence ledger read failed ({error})"
            else:
                if current_evidence != evidence_bytes:
                    evidence_valid, evidence_reason = False, "evidence ledger changed during context compilation"
    states = criterion_states(contract, evidence if evidence_valid else [])

    criteria = contract.get("acceptance_criteria", [])
    criterion_status = {}
    for index, criterion in enumerate(criteria, 1):
        identifier = criterion.get("id") if isinstance(criterion, dict) else f"AC{index}"
        statement = criterion.get("statement") if isinstance(criterion, dict) else str(criterion)
        status = states.get(identifier, {}).get("status", "PENDING")
        criterion_status[identifier] = {"statement": statement, "status": status}

    validators = []
    latest_evidence = None
    for entry in evidence if evidence_valid else []:
        if entry.get("source") == "validator" and isinstance(entry.get("validator_id"), str):
            validators.append({
                "validator_id": entry["validator_id"],
                "criterion_ids": entry.get("criterion_ids", []),
                "verdict": entry.get("verdict"),
                "exit_code": entry.get("exit_code"),
                "event_hash": entry.get("event_hash"),
            })
            latest_evidence = entry.get("event_hash")
    seen_validators = []
    for item in validators:
        if item not in seen_validators:
            seen_validators.append(item)

    resolutions = resolution_records(evidence) if evidence_valid else {}
    failed_approaches = []
    for entry in active_failures(failures, resolutions):
        failed_approaches.append({
            "tool": entry.get("tool"),
            "fingerprint": entry.get("fingerprint"),
            "cause": _truncate(entry.get("error", entry.get("reason", "unknown"))),
        })

    def recorded_files(state_key: str, source: str) -> list[str]:
        saved = state.get(state_key, [])
        paths = {path for path in saved if isinstance(path, str)} if isinstance(saved, list) else set()
        for entry in evidence if evidence_valid else []:
            if (isinstance(entry, dict) and entry.get("source") == source
                    and isinstance(entry.get("file"), str) and entry["file"]
                    and (entry.get("file_sha256") if source == "read"
                         else entry.get("success") is True and entry.get("mutation_phase") != "intent")):
                paths.add(entry["file"])
        return sorted(paths)

    decisions = state.get("decisions", [])
    risks = state.get("unresolved_risks", state.get("known_risks", []))
    summary = {
        "session": session_dir.name,
        "objective": contract.get("objective"),
        "mode": contract.get("mode"),
        "evidence_integrity": {"valid": evidence_valid, "reason": evidence_reason},
        "acceptance_criteria": criterion_status,
        "allowed_scope": contract.get("allowed_write_scope", []),
        "phase": state.get("phase"),
        "files_inspected": recorded_files("read_files", "read"),
        "files_modified": recorded_files("files_touched", "write"),
        "findings": state.get("findings", []),
        "decisions": decisions,
        "failed_approaches": failed_approaches,
        "validators_executed": seen_validators,
        "latest_evidence": latest_evidence,
        "unresolved_risks": risks if isinstance(risks, list) else [],
        "next_action": state.get("next_action"),
    }
    if max_tokens is None:
        return summary

    # Never drop the core contract/criteria/scope/next_action; degrade history lists first.
    omitted_fields: list[str] = []
    degrade_order = (
        "files_inspected",
        "findings",
        "decisions",
        "unresolved_risks",
        "validators_executed",
        "failed_approaches",
        "files_modified",
    )
    budget = {"max_tokens": max_tokens, "estimated_tokens": 0, "status": "ok",
              "omitted_fields": omitted_fields}
    summary["budget"] = budget

    def measured_size():
        # The serialized size includes the digits of the estimate itself.
        size = estimate_tokens(summary)
        while size != budget["estimated_tokens"]:
            budget["estimated_tokens"] = size
            size = estimate_tokens(summary)
        return size

    for field in degrade_order:
        if measured_size() <= max_tokens:
            break
        if summary[field]:
            summary[field] = []
            omitted_fields.append(field)
            budget["status"] = "trimmed"
    if measured_size() > max_tokens:
        budget["status"] = "budget_conflict"
        measured_size()
    return summary
