#!/usr/bin/env python3
"""Trigger evaluation: measure skill activation rate from predictions.

Input predictions JSONL: {"input": "...", "predicted": true/false}
Ground truth: eval/trigger-eval.json (intended true, non-activations false).

Outputs activation rate (intended), false-positive rate (non-activations),
and near-miss false-positive rate separately.

Usage:
  python benchmarks/runner/trigger_eval.py --predictions /tmp/preds.jsonl
"""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load_ground_truth():
    data = json.loads((ROOT / "eval/trigger-eval.json").read_text(encoding="utf-8"))
    truth = {}
    for field, expected in (("intended_activations", True), ("non_activations", False)):
        for item in data.get(field, []):
            if (not isinstance(item, dict) or not isinstance(item.get("input"), str)
                    or type(item.get("expect")) is not bool or item["expect"] is not expected):
                raise ValueError(f"{field} contains an invalid ground-truth case")
            if item["input"] in truth:
                raise ValueError(f"trigger ground truth duplicates input {item['input']!r}")
            truth[item["input"]] = expected
    near_miss_markers = ("regex", "summarize", "stack trace", "do not change",
                         "difference between", "configure my editor")
    near_miss = {inp for inp in truth if not truth[inp] and
                 any(m in inp.lower() for m in near_miss_markers)}
    return truth, near_miss


def load_predictions(path: str) -> dict:
    predictions = {}
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict) or not isinstance(row.get("input"), str):
            raise ValueError(f"line {line_number} must contain a string input and boolean prediction")
        item, predicted = row["input"], row.get("predicted")
        if item in predictions:
            raise ValueError(f"line {line_number} duplicates prediction input {item!r}")
        if type(predicted) is not bool:
            raise ValueError(f"line {line_number} prediction must be true or false")
        predictions[item] = predicted
    return predictions


def evaluate(predictions: dict) -> dict:
    truth, near_miss = load_ground_truth()
    if not isinstance(predictions, dict) or any(not isinstance(key, str) for key in predictions):
        raise ValueError("predictions must be an object keyed by trigger input")
    missing, extra = set(truth) - set(predictions), set(predictions) - set(truth)
    if missing or extra:
        raise ValueError(f"predictions must cover every trigger input exactly once; missing={len(missing)}, extra={len(extra)}")
    invalid = [item for item, value in predictions.items() if type(value) is not bool]
    if invalid:
        raise ValueError(f"predictions must be booleans; invalid inputs: {invalid[:3]}")
    intended = [inp for inp, exp in truth.items() if exp]
    non = [inp for inp, exp in truth.items() if not exp]
    near = [inp for inp in non if inp in near_miss]
    def rate(inputs):
        scored = [predictions[inp] for inp in inputs if inp in predictions]
        if not scored:
            return {"n": 0, "rate": None}
        return {"n": len(scored), "rate": round(sum(1 for v in scored if v) / len(scored), 4)}
    act = rate(intended)
    fpr = {"n": 0, "rate": None}
    non_scored = [predictions[inp] for inp in non if inp in predictions]
    if non_scored:
        fpr = {"n": len(non_scored),
               "rate": round(sum(1 for v in non_scored if v) / len(non_scored), 4)}
    near_scored = [predictions[inp] for inp in near if inp in predictions]
    near_fpr = {"n": len(near_scored),
                "rate": round(sum(1 for v in near_scored if v) / len(near_scored), 4)} if near_scored else {"n": 0, "rate": None}
    passed = ((act["rate"] is not None and act["rate"] >= 0.95) and
              (fpr["rate"] is not None and fpr["rate"] <= 0.05))
    return {"activation_rate": act, "false_positive_rate": fpr,
            "near_miss_fpr": near_fpr, "passed": bool(passed)}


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
