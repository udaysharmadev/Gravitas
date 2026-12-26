"""Ensure active Python modules specify explicit encoding for text file I/O."""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _active_python_files() -> list[Path]:
    paths: list[Path] = []
    paths.extend(sorted(ROOT.glob("gravitas_*.py")))
    for directory in (
        ROOT / "plugins" / "gravitas-antigravity" / "scripts",
        ROOT / "skills" / "gravitas" / "scripts",
        ROOT / "scripts",
        ROOT / "eval",
        ROOT / "benchmarks",
    ):
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            if rel.startswith(("benchmarks/legacy/", "benchmarks/repository_tasks/")):
                continue
            paths.append(path)
    return paths


def _is_binary_open(call: ast.Call) -> bool:
    mode = None
    if len(call.args) >= 2 and isinstance(call.args[1], ast.Constant) and isinstance(call.args[1].value, str):
        mode = call.args[1].value
    for keyword in call.keywords:
        if keyword.arg == "mode" and isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, str):
            mode = keyword.value.value
    return bool(mode and "b" in mode)


def _find_missing_encoding(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    rel = path.relative_to(ROOT).as_posix()
    findings: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if any(keyword.arg == "encoding" for keyword in node.keywords):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "read_text":
            if len(node.args) < 1:
                findings.append(f"{rel}:{node.lineno}: read_text() missing encoding")
        elif isinstance(func, ast.Attribute) and func.attr == "write_text":
            if len(node.args) < 2:
                findings.append(f"{rel}:{node.lineno}: write_text() missing encoding")
        elif isinstance(func, ast.Name) and func.id == "open":
            if not _is_binary_open(node) and len(node.args) < 4:
                findings.append(f"{rel}:{node.lineno}: open() missing encoding")
    return findings


class TestUtf8IoEncoding(unittest.TestCase):
    def test_active_modules_specify_explicit_text_encoding(self) -> None:
        violations: list[str] = []
        for path in _active_python_files():
            violations.extend(_find_missing_encoding(path))
        self.assertEqual(
            violations,
            [],
            "Text file I/O missing explicit encoding='utf-8':\n" + "\n".join(violations),
        )


if __name__ == "__main__":
    unittest.main()
