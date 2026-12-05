#!/usr/bin/env python3
"""Offline diagnostic for ranked context retrieval on a pinned repository.

The public labels are a small, non-exhaustive development set of direct
imports. This is not a model episode, secret holdout, or publication result.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

from repository_fixture import archive, unpack

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "plugins/gravitas-antigravity/scripts"
sys.path.insert(0, str(SCRIPTS))
from gravitas_repo import get_index, rank_related

CASES = ROOT / "benchmarks/context_eval/cases.json"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def local_file(root: Path, name: str) -> Path:
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or ".." in path.parts or "\\" in name:
        raise ValueError(f"invalid fixture path: {name}")
    target = (root / Path(*path.parts)).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        raise ValueError(f"fixture path unavailable: {name}")
    return target


def imports_module(path: Path, module: str) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return any(
        (isinstance(node, ast.ImportFrom) and node.module is not None and node.module.split(".")[-1] == module)
        or (isinstance(node, ast.Import) and any(alias.name.split(".")[-1] == module for alias in node.names))
        for node in ast.walk(tree)
    )


def evaluate(root: Path, cases: list[dict], limit: int) -> list[dict]:
    if type(limit) is not int or limit <= 0:
        raise ValueError("limit must be positive")
    index = get_index(root, refresh=False)
    rows = []
    seen = set()
    for case in cases:
        identifier, target, relevant = case["id"], case["target"], case["relevant"]
        if (not isinstance(identifier, str) or not identifier or identifier in seen
                or not isinstance(relevant, list) or not relevant or len(relevant) != len(set(relevant))):
            raise ValueError("invalid or duplicate case")
        seen.add(identifier)
        module = local_file(root, target).stem
        for path in relevant:
            if path == target or not imports_module(local_file(root, path), module):
                raise ValueError(f"label is not a direct import: {identifier} {path}")
        if target not in index["files"]:
            raise ValueError(f"target not indexed: {target}")
        ranked = [entry["path"] for entry in rank_related(index, target)[:limit]]
        baseline = sorted(path for path in index["files"]
                          if path != target and Path(path).parent == Path(target).parent)[:limit]
        gold = set(relevant)
        def result(predicted):
            hits = sorted(gold.intersection(predicted))
            return {"selected": predicted, "hits": hits, "relevant_count": len(gold),
                    "precision": len(hits) / len(predicted) if predicted else 0.0,
                    "recall": len(hits) / len(gold),
                    "source_bytes": sum(local_file(root, path).stat().st_size for path in predicted)}
        rows.append({"id": identifier, "target": target, "relevant": relevant,
                     "ranked": result(ranked), "same_directory": result(baseline)})
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT, help="Local Git repository containing the pinned revision")
    parser.add_argument("--limit", type=int, default=5, help="Maximum files per selector per case")
    args = parser.parse_args()
    try:
        raw = CASES.read_bytes()
        dataset = json.loads(raw)
        if (not isinstance(dataset, dict) or dataset.get("version") != 1 or dataset.get("license") != "MIT"
                or not isinstance(dataset.get("cases"), list) or not dataset["cases"]
                or not isinstance(dataset.get("commit"), str)
                or not re.fullmatch(r"[0-9a-f]{40}", dataset["commit"])):
            raise ValueError("invalid context evaluation dataset")
        data = archive(args.repo.resolve(), dataset["commit"])
        with tempfile.TemporaryDirectory(prefix="gravitas-context-eval-") as tmp:
            root = Path(tmp) / "repository"
            unpack(data, root)
            if sha256((root / "LICENSE").read_bytes()) != dataset.get("license_sha256"):
                raise ValueError("pinned repository license does not match dataset")
            rows = evaluate(root, dataset["cases"], args.limit)
        summary = {}
        for method in ("ranked", "same_directory"):
            hits = sum(len(row[method]["hits"]) for row in rows)
            total = sum(row[method]["relevant_count"] for row in rows)
            retrieved = sum(len(row[method]["selected"]) for row in rows)
            summary[method] = {"cases": len(rows), "hits": hits, "retrieved": retrieved,
                               "labels": total,
                               "micro_precision": hits / retrieved if retrieved else 0.0,
                               "micro_recall": hits / total,
                               "source_bytes": sum(row[method]["source_bytes"] for row in rows)}
        git_version = subprocess.run(["git", "--version"], capture_output=True, text=True,
                                     timeout=10, check=False)
        report = {"evidence_kind": "development_diagnostic", "publication_eligible": False,
                  "dataset_version": dataset["version"], "repository_url": dataset["repository_url"],
                  "repository_commit": dataset["commit"], "license": dataset["license"],
                  "license_sha256": dataset["license_sha256"],
                  "archive_sha256": sha256(data), "dataset_sha256": sha256(raw),
                  "evaluator_sha256": sha256(Path(__file__).read_bytes()),
                  "archive_helper_sha256": sha256((ROOT / "benchmarks/runner/repository_fixture.py").read_bytes()),
                  "retriever_sha256": sha256((SCRIPTS / "gravitas_repo.py").read_bytes()),
                  "python_version": sys.version.split()[0], "git_version": git_version.stdout.strip(),
                  "limit": args.limit, "summary": summary,
                  "limitations": ["Public, non-exhaustive direct-import labels from one repository; not a holdout or model comparison.",
                                  "Direct-import retrieval metrics do not measure symptom-conditioned task success or solve rate.",
                                  "Archived checkout has no Git history, so co-change ranking is unavailable.",
                                  "Selectors use equal file counts, not equal token budgets; bytes are reported separately."],
                  "cases": rows}
    except (OSError, ValueError, KeyError, TypeError, SyntaxError, subprocess.TimeoutExpired, tarfile.TarError) as error:
        print(json.dumps({"status": "INVALID", "error": str(error)}))
        return 2
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
