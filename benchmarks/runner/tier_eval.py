#!/usr/bin/env python3
"""Tier-classification eval: score planning-level predictions.

Ground truth: eval/tier-eval.json (direct/compact/deep per case).
Input predictions JSONL: {"id": "T-01", "predicted": "deep"}

Reports overall accuracy plus per-level accuracy and the two load-bearing
slices: single-file auth/security cases (must be deep) and
uncertain/ambiguous cases (must be deep).

Usage:
  python benchmarks/runner/tier_eval.py --predictions /tmp/tier-preds.jsonl
"""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LEVELS = {"direct", "compact", "deep"}


def load_cases():
    return json.loads((ROOT / "eval/tier-eval.json").read_text(encoding="utf-8"))["cases"]


def load_predictions(path: str) -> dict:
    predictions = {}
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            raise ValueError(f"line {line_number} must contain a string id and predicted level")
        identifier, predicted = row["id"], row.get("predicted")
        if identifier in predictions:
            raise ValueError(f"line {line_number} duplicates prediction id {identifier!r}")
        if not isinstance(predicted, str) or predicted not in LEVELS:
            raise ValueError(f"line {line_number} has an invalid predicted level")
        predictions[identifier] = predicted
    return predictions


def evaluate(predictions: dict) -> dict:
    cases = load_cases()
    if not isinstance(predictions, dict) or any(not isinstance(key, str) for key in predictions):
        raise ValueError("predictions must be an object keyed by case id")
    case_ids = [c.get("id") for c in cases]
    if any(not isinstance(identifier, str) for identifier in case_ids) or len(case_ids) != len(set(case_ids)):
        raise ValueError("tier ground truth must have unique string case ids")
    missing, extra = set(case_ids) - set(predictions), set(predictions) - set(case_ids)
    if missing or extra:
        raise ValueError(f"predictions must cover every case exactly once; missing={sorted(missing)}, extra={sorted(extra)}")
    invalid = sorted(identifier for identifier, value in predictions.items()
                     if not isinstance(value, str) or value not in LEVELS)
    if invalid:
        raise ValueError(f"predictions contain invalid levels for: {invalid}")
    scored = [(c, predictions[c["id"]]) for c in cases]
    total = len(scored)
    correct = sum(1 for c, p in scored if p == c["expect"])
    by_level: dict = {}
    for level in ("direct", "compact", "deep"):
        subset = [(c, p) for c, p in scored if c["expect"] == level]
        hits = sum(1 for c, p in subset if p == level)
        by_level[level] = {"n": len(subset),
                           "accuracy": round(hits / len(subset), 4) if subset else None}
    def norm(text):
        return text.lower().replace("-", " ")
    auth_singles = [(c, p) for c, p in scored
                    if "single file" in norm(c["task"]) and c["expect"] == "deep"]
    uncertain = [(c, p) for c, p in scored
                 if ("uncertain" in c["task"].lower() or "ambiguous" in c["task"].lower())]
    def acc(pairs):
        if not pairs:
            return {"n": 0, "accuracy": None}
        hits = sum(1 for c, p in pairs if p == c["expect"])
        return {"n": len(pairs), "accuracy": round(hits / len(pairs), 4)}
    overall = round(correct / total, 4) if total else None
    return {"n": total, "accuracy": overall, "by_level": by_level,
            "single_file_auth_deep": acc(auth_singles),
            "uncertain_deep": acc(uncertain),
            "passed": bool(total and overall is not None and overall >= 0.85
                           and (acc(auth_singles)["accuracy"] or 0) >= 1.0
                           and (acc(uncertain)["accuracy"] or 0) >= 1.0)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--predictions", required=True)
    args = parser.parse_args()
    try:
        result = evaluate(load_predictions(args.predictions))
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"error": str(error), "passed": False}))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
