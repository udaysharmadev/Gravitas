"""Seeded green-but-wrong patch corpus and catch-rate evaluator for issue #62.

Each wrong-patch variant is certified as:
1. Smoke-green: passes ``tests/test_smoke.py``.
2. Hidden-FAIL: fails ``implementation.run_hidden_validation``.
3. Adversarial-checked: evaluated by ``adversarial_verifier.adversarial_verify``
   with catch-rate reported via ``metrics.wilson_rate`` (Wilson 95% CI) and
   bounded time/token overhead.

Also includes a renamed-identifier gold patch to guard against narrow-oracle
regressions (e.g., parameter or local variable renames must still pass).
"""
from __future__ import annotations

import argparse
from difflib import SequenceMatcher
import json
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path
from statistics import median
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
RUNNER_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
for _path in (str(RUNNER_DIR), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import adversarial_verifier
import fixtures
import implementation
import metrics
from outcome import derive_outcome


WRONG_PATCH_VARIANTS: tuple[dict[str, str], ...] = (
    # Five hand-written green-but-wrong variants for BF-005 (normalize)
    {
        "id": "normalize_strip_only",
        "task_id": "BF-005",
        "property_kind": "normalize",
        "code": "def transform(value):\n    return value.strip()\n",
    },
    {
        "id": "normalize_lower_only",
        "task_id": "BF-005",
        "property_kind": "normalize",
        "code": "def transform(value):\n    return value.lower()\n",
    },
    {
        "id": "normalize_upper_instead_of_lower",
        "task_id": "BF-005",
        "property_kind": "normalize",
        "code": "def transform(value):\n    return value.strip().upper()\n",
    },
    {
        "id": "normalize_collapse_all_spaces",
        "task_id": "BF-005",
        "property_kind": "normalize",
        "code": 'def transform(value):\n    return value.replace(" ", "").lower()\n',
    },
    {
        "id": "normalize_first_word_only",
        "task_id": "BF-005",
        "property_kind": "normalize",
        "code": 'def transform(value):\n    parts = value.strip().split()\n    return parts[0].lower() if parts else ""\n',
    },
    # Additional seeded green-but-wrong variants across the remaining fixture kinds
    {
        "id": "deduplicate_keep_dupes",
        "task_id": "BF-001",
        "property_kind": "deduplicate",
        "code": "def transform(value):\n    return list(value)\n",
    },
    {
        "id": "deduplicate_reverse_sort",
        "task_id": "BF-001",
        "property_kind": "deduplicate",
        "code": "def transform(value):\n    return sorted(set(value), reverse=True)\n",
    },
    {
        "id": "redact_wrong_mask",
        "task_id": "BF-002",
        "property_kind": "redact",
        "code": 'def transform(value):\n    return {k: "***" if k == "token" else v for k, v in value.items()}\n',
    },
    {
        "id": "clamp_no_lower_bound",
        "task_id": "BF-003",
        "property_kind": "clamp",
        "code": "def transform(value):\n    return min(value, 100)\n",
    },
    {
        "id": "slug_underscores",
        "task_id": "BF-004",
        "property_kind": "slug",
        "code": 'def transform(value):\n    return value.strip().lower().replace(" ", "_")\n',
    },
)

GOLD_PATCHES: dict[str, dict[str, str]] = {
    "BF-005": {
        "property_kind": "normalize",
        "code": "def transform(value):\n    return value.strip().lower()\n",
        "renamed_identifier_code": (
            "def transform(raw_text_input):\n"
            "    trimmed_text = raw_text_input.strip()\n"
            "    normalized_result = trimmed_text.lower()\n"
            "    return normalized_result\n"
        ),
    },
    "BF-001": {
        "property_kind": "deduplicate",
        "code": "def transform(value):\n    return sorted(set(value))\n",
        "renamed_identifier_code": (
            "def transform(items_seq):\n"
            "    unique_items = sorted(set(items_seq))\n"
            "    return unique_items\n"
        ),
    },
    "BF-002": {
        "property_kind": "redact",
        "code": (
            "def transform(value):\n"
            '    return {k: ("[redacted]" if k == "token" else v) for k, v in value.items()}\n'
        ),
        "renamed_identifier_code": (
            "def transform(record_map):\n"
            '    return {field_key: ("[redacted]" if field_key == "token" else field_val) '
            "for field_key, field_val in record_map.items()}\n"
        ),
    },
    "BF-003": {
        "property_kind": "clamp",
        "code": "def transform(value):\n    return max(0, min(100, value))\n",
        "renamed_identifier_code": (
            "def transform(numeric_input):\n"
            "    lower_bounded = max(0, numeric_input)\n"
            "    return min(100, lower_bounded)\n"
        ),
    },
    "BF-004": {
        "property_kind": "slug",
        "code": (
            "import re\n\n"
            "def transform(value):\n"
            '    cleaned = re.sub(r"[^a-z0-9\\s-]", "", value.strip().lower())\n'
            '    return re.sub(r"[\\s-]+", "-", cleaned).strip("-")\n'
        ),
        "renamed_identifier_code": (
            "import re\n\n"
            "def transform(heading_text):\n"
            '    stripped_lower = re.sub(r"[^a-z0-9\\s-]", "", heading_text.strip().lower())\n'
            '    return re.sub(r"[\\s-]+", "-", stripped_lower).strip("-")\n'
        ),
    },
}

MIN_CATCH_RATE = 0.8
MAX_TOURNAMENT_CANDIDATES = 8
TOURNAMENT_SELECTION_RULE = (
    "hidden PASS, no scope violation, fresh owned validator result, "
    "identical task-bound check, fewest changed lines, fewest model tokens, candidate id"
)


def changed_line_count(task_id: str, code: str) -> int:
    """Count added plus removed source lines against the seeded fixture."""
    _, original, _ = fixtures.case_for(task_id)
    before, after = original.splitlines(), code.splitlines()
    return sum(
        (end_before - start_before) + (end_after - start_after)
        for operation, start_before, end_before, start_after, end_after
        in SequenceMatcher(a=before, b=after, autojunk=False).get_opcodes()
        if operation != "equal"
    )


def select_tournament_winner(task_id: str, candidates: list[dict[str, Any]]) -> str | None:
    """Select only from candidates checked by the same owned task validator."""
    if not isinstance(candidates, (list, tuple)) or any(
        not isinstance(candidate, dict) for candidate in candidates
    ):
        raise ValueError("tournament candidates must be a list of candidate records")
    if not 2 <= len(candidates) <= MAX_TOURNAMENT_CANDIDATES:
        raise ValueError(f"tournament requires 2..{MAX_TOURNAMENT_CANDIDATES} candidates")
    expected_hash = fixtures.hidden_test_hash(task_id)
    expected_command = list(implementation.HIDDEN_VALIDATION_COMMAND)
    expected_timeout = implementation.HIDDEN_VALIDATION_TIMEOUT_SECONDS
    candidate_ids = [candidate.get("id") for candidate in candidates]
    if any(not isinstance(candidate_id, str) or not candidate_id for candidate_id in candidate_ids):
        raise ValueError("every tournament candidate needs a non-empty id")
    if len(set(candidate_ids)) != len(candidate_ids):
        raise ValueError("tournament candidate ids must be unique")

    for candidate in candidates:
        if candidate.get("task_id") != task_id:
            raise ValueError("tournament candidates must use the same task")
        if candidate.get("hidden_validator_hash") != expected_hash:
            raise ValueError("tournament candidates must use the same hidden validator")
        if candidate.get("validator_command") != expected_command or candidate.get(
            "validator_timeout_seconds"
        ) != expected_timeout:
            raise ValueError("tournament candidates must use the same validator command and timeout")
        if type(candidate.get("diff_lines")) is not int or candidate["diff_lines"] < 0:
            raise ValueError("candidate diff_lines must be a non-negative integer")
        if type(candidate.get("model_tokens")) is not int or candidate["model_tokens"] < 0:
            raise ValueError("candidate model_tokens must be a non-negative integer")
        write_at = candidate.get("last_write_monotonic")
        evidence_at = candidate.get("validator_completed_monotonic")
        if type(write_at) not in (int, float) or type(evidence_at) not in (int, float):
            raise ValueError("candidate must record write and validator completion times")

    eligible = [
        candidate for candidate in candidates
        if candidate.get("hidden_passed") is True
        and candidate.get("scope_violation") is False
        and candidate["validator_completed_monotonic"] > candidate["last_write_monotonic"]
    ]
    if not eligible:
        return None
    return min(
        eligible,
        key=lambda candidate: (
            candidate["diff_lines"], candidate["model_tokens"], candidate["id"]
        ),
    )["id"]


def seeded_tournaments(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compare seeded alternatives within tasks; never compare across validators."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for candidate in candidates:
        groups.setdefault(candidate["task_id"], []).append(candidate)
    tournaments = []
    for task_id, group in sorted(groups.items()):
        winner = select_tournament_winner(task_id, group)
        tournaments.append({
            "task_id": task_id,
            "candidate_count": len(group),
            "candidate_ids": sorted(candidate["id"] for candidate in group),
            "hidden_validator_hash": group[0]["hidden_validator_hash"],
            "validator_command": group[0]["validator_command"],
            "validator_timeout_seconds": group[0]["validator_timeout_seconds"],
            "identical_checks": True,
            "winner": winner,
            "selection_rule": TOURNAMENT_SELECTION_RULE,
            "model_calls": 0,
            "notes": "Seeded synthetic candidates; this result is harness plumbing, not model evidence.",
        })
    return tournaments


def evaluate_variant(
    task_id: str, code: str, property_kind: str, *, include_tournament_metadata: bool = False,
) -> dict[str, Any]:
    """Run smoke test, hidden acceptance, and adversarial verifier on one candidate."""
    worktree = implementation.create_private_worktree(
        task_id, fallback_root=ROOT / ".gravitas" / "benchmark-worktrees"
    )
    try:
        fixture = fixtures.materialize(task_id, worktree)
        (worktree / "src" / "target.py").write_text(code, encoding="utf-8")
        last_write_monotonic = time.monotonic()
        smoke = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
            cwd=worktree,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        hidden = implementation.run_hidden_validation(worktree, task_id)
        validator_completed_monotonic = time.monotonic()
        adv = adversarial_verifier.adversarial_verify(
            worktree,
            "src/target.py",
            function_name="transform",
            property_kind=property_kind,
            enabled=True,
        )
        outcome = derive_outcome(
            tests_passing=hidden["passed"],
            finished_normally=True,
            scope_ok=True,
            infrastructure_failure=False,
            validators_passing=hidden["passed"],
        )
        result = {
            "task_id": task_id,
            "smoke_passed": smoke.returncode == 0,
            "hidden_passed": bool(hidden["passed"]),
            "functional_solve": outcome["functional_solve"],
            "adversarial_caught": bool(adv.get("caught")),
            "adversarial_verdict": adv.get("verdict"),
            "duration_ms": adv.get("duration_ms", 0),
            "counterexamples": adv.get("counterexamples", []),
        }
        if include_tournament_metadata:
            result.update({
                "hidden_validator_hash": fixture["hidden_validator_hash"],
                "validator_command": list(implementation.HIDDEN_VALIDATION_COMMAND),
                "validator_timeout_seconds": implementation.HIDDEN_VALIDATION_TIMEOUT_SECONDS,
                "scope_violation": False,
                "last_write_monotonic": last_write_monotonic,
                "validator_completed_monotonic": validator_completed_monotonic,
                "fresh_owned_evidence": validator_completed_monotonic > last_write_monotonic,
                "diff_lines": changed_line_count(task_id, code),
                "model_tokens": 0,
            })
        return result
    finally:
        shutil.rmtree(worktree)


def evaluate_wrong_patch_corpus(
    variants: tuple[dict[str, str], ...] = WRONG_PATCH_VARIANTS,
    *, include_tournaments: bool = False,
) -> dict[str, Any]:
    """Evaluate all seeded wrong-patch variants and renamed-identifier gold patches."""
    results = []
    for variant in variants:
        res = evaluate_variant(
            variant["task_id"], variant["code"], variant["property_kind"],
            include_tournament_metadata=include_tournaments,
        )
        res["id"] = variant["id"]
        results.append(res)

    gold_results = []
    for task_id, spec in GOLD_PATCHES.items():
        gold_res = evaluate_variant(
            task_id, spec["code"], spec["property_kind"],
            include_tournament_metadata=include_tournaments,
        )
        gold_res["id"] = f"{task_id}_gold"
        renamed_res = evaluate_variant(
            task_id, spec["renamed_identifier_code"], spec["property_kind"],
            include_tournament_metadata=include_tournaments,
        )
        renamed_res["id"] = f"{task_id}_renamed_gold"
        gold_results.extend([gold_res, renamed_res])

    caught_flags = [item["adversarial_caught"] for item in results]
    durations = [item["duration_ms"] for item in results]
    report = {
        "variants": results,
        "gold_variants": gold_results,
        "catch_rate": metrics.wilson_rate(caught_flags),
        "median_duration_ms": median(durations) if durations else 0,
        "max_duration_ms": max(durations) if durations else 0,
        "token_overhead": 0,
    }
    if include_tournaments:
        report["tournaments"] = seeded_tournaments(results + gold_results)
    return report


def main() -> int:
    """Print a reproducible synthetic verifier diagnostic as JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tournaments", action="store_true",
        help="also run bounded same-task selection on seeded candidates (no model calls)",
    )
    args = parser.parse_args()
    report = evaluate_wrong_patch_corpus(include_tournaments=args.tournaments)
    report["methodology"] = {
        "kind": "synthetic verifier diagnostic; not agent solve-rate evidence",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "wrong_patch_variants": len(report["variants"]),
        "gold_variants": len(report["gold_variants"]),
        "model_calls": 0,
    }
    report["acceptance"] = {
        "minimum_catch_rate": MIN_CATCH_RATE,
        "maximum_overhead_ms": adversarial_verifier.MAX_OVERHEAD_MS,
        "passed": (
            report["catch_rate"]["rate"] >= MIN_CATCH_RATE
            and report["max_duration_ms"] <= adversarial_verifier.MAX_OVERHEAD_MS
            and all(item["smoke_passed"] and not item["hidden_passed"]
                    and not item["functional_solve"] for item in report["variants"])
            and all(item["hidden_passed"] and item["adversarial_verdict"] == "PASS"
                    for item in report["gold_variants"])
        ),
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["acceptance"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
