#!/usr/bin/env python3
"""Deterministic repository graph for the Gravitas Context Engine.

Normalized relations per file:

- defines: top-level symbols (functions, classes, interfaces, types)
- imports: raw module specifiers found in import statements
- imported_by: repo files whose imports resolve to this file (heuristic:
  the specifier's last path segment matches the file stem)
- callers: repo files referencing a defined symbol or importing the file
- tested_by: test/spec files covering it (path convention or import)
- configured_by: nearest config files walking up to the root
- co_changed: files frequently committed together (git log, bounded)

No vector database, no model calls, no full-repo loading by default: the
index is built once per root, cached under ``.gravitas/repo-index.json``
with mtime+size invalidation, and queries return ranked subsets with
reasons. Scores are ordinal ranking heuristics, not calibrated weights.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

INDEX_VERSION = 3
INDEX_NAME = "repo-index.json"
MAX_FILES = 20000
MAX_SOURCE_BYTES = 1_000_000
MAX_SCOUT_TARGETS = 60
MAX_SCOUT_LINES = 20_000
GIT_LOG_COMMITS = 50

SOURCE_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
                   ".go", ".rs", ".java", ".cs", ".rb", ".php"}
SKIP_PARTS = {".git", ".gravitas", "node_modules", "__pycache__", "dist",
              "build", "target", "vendor", ".venv", "venv"}
CONFIG_NAMES = {"pyproject.toml", "package.json", "tsconfig.json", "Cargo.toml",
                "go.mod", "pom.xml", "build.gradle", "composer.json", "Makefile",
                "tox.ini", "setup.cfg", ".eslintrc", "eslint.config.js",
                "pytest.ini", "vitest.config.ts", "jest.config.js"}

SYMBOL_PATTERNS = (
    re.compile(r"^\s*(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)", re.M),
    re.compile(r"^\s*(?:export\s+)?(?:class|interface|type|enum|function)\s+([A-Za-z_][A-Za-z0-9_]*)", re.M),
    re.compile(r"^\s*(?:func\s+\(\w+\s+[\w*]+\))?\s*func\s+([A-Za-z_][A-Za-z0-9_]*)", re.M),
    re.compile(r"^\s*(?:pub\s+)?(?:fn|struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)", re.M),
)

IMPORT_PATTERNS = (
    re.compile(r"^\s*(?:import|from)\s+([A-Za-z0-9_./@-]+)", re.M),
    re.compile(r"require\(\s*['\"]([^'\"]+)['\"]\s*\)"),
    re.compile(r"^\s*use\s+([A-Za-z0-9_:\\]+)", re.M),
)


def iter_source_files(root: Path, *, status: dict | None = None):
    root = root.resolve()
    candidates: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        dirnames[:] = [name for name in dirnames if name not in SKIP_PARTS]
        current_dir = Path(dirpath)
        for name in filenames:
            path = current_dir / name
            if path.suffix not in SOURCE_SUFFIXES or not path.is_file():
                continue
            try:
                if not path.resolve().is_relative_to(root):
                    continue
            except (OSError, RuntimeError):
                continue
            candidates.append(path)
    for count, path in enumerate(sorted(candidates), 1):
        if count > MAX_FILES:
            if status is not None:
                status["truncated"] = True
            return
        yield path


def read_source(path: Path, *, issues: list | None = None,
                relative: str = "") -> tuple[str, str | None, int | None]:
    """Read a bounded source snapshot with a raw-content hash and line count."""
    try:
        if path.stat().st_size > MAX_SOURCE_BYTES:
            if issues is not None:
                issues.append({"reason": "source-too-large", "path": relative})
            return "", None, None
        raw = path.read_bytes()
        if len(raw) > MAX_SOURCE_BYTES:
            if issues is not None:
                issues.append({"reason": "source-too-large", "path": relative})
            return "", None, None
        text = raw.decode("utf-8", errors="ignore")
        return text, hashlib.sha256(raw).hexdigest(), len(text.splitlines())
    except OSError:
        if issues is not None:
            issues.append({"reason": "source-unreadable", "path": relative})
        return "", None, None


def read_text(path: Path, *, issues: list | None = None, relative: str = "") -> str:
    return read_source(path, issues=issues, relative=relative)[0]


def extract_symbols(text: str) -> list[str]:
    found: list[str] = []
    for pattern in SYMBOL_PATTERNS:
        for match in pattern.finditer(text):
            name = match.group(1)
            if name and name not in found:
                found.append(name)
    return found[:200]


def extract_imports(text: str) -> list[str]:
    found: list[str] = []
    for pattern in IMPORT_PATTERNS:
        for match in pattern.finditer(text):
            spec = match.group(1).strip().strip("'\"")
            if spec and spec not in found:
                found.append(spec)
    return found[:200]


def specifier_stem(spec: str) -> str:
    tail = spec.replace("\\", "/").split("/")[-1]
    tail = tail.split(".")[0] if "." in tail and not tail.startswith(".") else tail
    return tail.lstrip(".") or spec


def is_test_path(relative: str) -> bool:
    lowered = relative.lower()
    name = lowered.rsplit("/", 1)[-1]
    return (name.startswith("test_") or name.endswith("_test.py")
            or ".test." in name or ".spec." in name or "/test/" in lowered
            or "/tests/" in lowered or lowered.startswith("test"))


def co_changed_pairs(root: Path) -> dict[str, dict[str, int]]:
    """Map file -> {co-committed file: count} from recent git history."""
    try:
        result = subprocess.run(
            ["git", "log", f"-n{GIT_LOG_COMMITS}", "--name-only", "--pretty=format:COMMIT:%H"],
            cwd=root, text=True, capture_output=True, check=False, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if result.returncode != 0:
        return {}
    pairs: dict[str, dict[str, int]] = {}
    current: list[str] = []

    def flush(files: list[str]) -> None:
        unique = sorted(set(files))
        if len(unique) > 1:
            for left in unique:
                bucket = pairs.setdefault(left, {})
                for right in unique:
                    if right != left:
                        bucket[right] = bucket.get(right, 0) + 1

    for line in result.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("COMMIT:"):
            flush(current)
            current = []
        elif stripped:
            current.append(stripped)
    flush(current)
    return pairs


_IDENT_BOUNDARY = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")


def build_index(root: Path) -> dict:
    root = root.resolve()
    files: dict[str, dict] = {}
    texts: dict[str, str] = {}
    status: dict = {}
    issues: list[dict] = []
    for path in iter_source_files(root, status=status):
        relative = path.relative_to(root).as_posix()
        text, content_sha256, line_count = read_source(path, issues=issues, relative=relative)
        try:
            stat = path.stat()
            fingerprint = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            issues.append({"reason": "source-stat-unavailable", "path": relative})
            continue
        texts[relative] = text
        files[relative] = {
            "symbols": extract_symbols(text),
            "imports": extract_imports(text),
            "test": is_test_path(relative),
            "fingerprint": list(fingerprint),
            "content_sha256": content_sha256,
            "line_count": line_count,
        }
    index = {"version": INDEX_VERSION, "root": str(root), "files": files}
    if status.get("truncated"):
        issues.append({"reason": "source-file-limit"})
    _attach_relations(index, root, issues, texts=texts)
    return index


def _attach_relations(
    index: dict, root: Path, issues: list[dict], *, texts: dict[str, str] | None = None
) -> None:
    files = index["files"]
    stems: dict[str, list[str]] = {}
    file_stems: dict[str, str] = {}
    for relative in files:
        stem = Path(relative).stem
        file_stems[relative] = stem
        stems.setdefault(stem, []).append(relative)

    importers_by_target: dict[str, set[str]] = {}
    for other, other_info in files.items():
        for spec in other_info["imports"]:
            for target in stems.get(specifier_stem(spec), ()):
                if target != other:
                    importers_by_target.setdefault(target, set()).add(other)

    cached_texts = dict(texts) if texts is not None else {}
    symbol_mentions: dict[str, set[str]] = {}
    for relative in files:
        text = cached_texts.get(relative)
        if text is None:
            text = read_text(root / relative, issues=issues, relative=relative)
            cached_texts[relative] = text
        for token in set(_IDENT_BOUNDARY.findall(text)):
            symbol_mentions.setdefault(token, set()).add(relative)

    test_files = [other for other, other_info in files.items() if other_info["test"]]
    dir_configs: dict[Path, list[str]] = {}

    def configs_for_dir(directory: Path) -> list[str]:
        cached = dir_configs.get(directory)
        if cached is not None:
            return cached
        found: list[str] = []
        try:
            for child in directory.iterdir():
                if child.name in CONFIG_NAMES:
                    found.append(child.relative_to(root).as_posix())
        except OSError:
            pass
        if directory != root and root in directory.parents:
            found.extend(configs_for_dir(directory.parent))
        dir_configs[directory] = found
        return found

    for relative, info in files.items():
        importers = sorted(importers_by_target.get(relative, ()))
        importer_set = set(importers)
        callers = set(importers)
        for symbol in info["symbols"]:
            callers.update(symbol_mentions.get(symbol, ()))
        callers.discard(relative)
        info["imported_by"] = importers
        info["callers"] = sorted(callers)
        stem = file_stems[relative]
        info["tested_by"] = sorted(
            other for other in test_files
            if other != relative
            and (other in callers or other in importer_set or stem in other))
        info["configured_by"] = sorted(configs_for_dir((root / relative).parent))
    pairs = co_changed_pairs(root)
    for relative, info in files.items():
        bucket = pairs.get(relative, {})
        info["co_changed"] = sorted(bucket, key=lambda name: (-bucket[name], name))[:10]
    index["limitations"] = [dict(items) for items in sorted({tuple(sorted(issue.items())) for issue in issues})]


def configured_by(root: Path, relative: str) -> list[str]:
    found = []
    directory = (root / relative).parent
    while True:
        try:
            for child in directory.iterdir():
                if child.name in CONFIG_NAMES:
                    found.append(child.relative_to(root).as_posix())
        except OSError:
            pass
        if directory == root or root not in directory.parents:
            break
        directory = directory.parent
    return found


def index_path(root: Path) -> Path:
    return root.resolve() / ".gravitas" / INDEX_NAME


def load_index(root: Path) -> dict | None:
    path = index_path(root)
    if not path.exists():
        return None
    try:
        index = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(index, dict) or index.get("version") != INDEX_VERSION:
        return None
    if index.get("root") != str(root.resolve()):
        return None
    files, limitations = index.get("files"), index.get("limitations")
    if not isinstance(files, dict) or not isinstance(limitations, list):
        return None
    if any(not isinstance(item, dict) or not isinstance(item.get("reason"), str)
           or not item["reason"] or ("path" in item and not isinstance(item["path"], str))
           for item in limitations):
        return None
    list_fields = ("symbols", "imports", "imported_by", "callers", "tested_by", "configured_by", "co_changed")
    for name, info in files.items():
        if not isinstance(name, str) or not name:
            return None
        relative = PurePosixPath(name.replace("\\", "/"))
        if relative.is_absolute() or not relative.parts or ".." in relative.parts:
            return None
        if not isinstance(info, dict) or not isinstance(info.get("test"), bool):
            return None
        fingerprint = info.get("fingerprint")
        if (not isinstance(fingerprint, list) or len(fingerprint) != 2
                or any(type(value) is not int for value in fingerprint) or fingerprint[1] < 0):
            return None
        content_sha256 = info.get("content_sha256")
        line_count = info.get("line_count")
        if ((content_sha256 is not None
             and (not isinstance(content_sha256, str)
                  or not re.fullmatch(r"[0-9a-f]{64}", content_sha256)))
                or (line_count is not None and (type(line_count) is not int or line_count < 0))
                or (content_sha256 is None) != (line_count is None)):
            return None
        if any(not isinstance(info.get(field), list)
               or any(not isinstance(value, str) for value in info[field]) for field in list_fields):
            return None
    return index


def _refresh_index(
    root: Path, index: dict, *, force_paths: set[str] | None = None
) -> tuple[dict, bool]:
    """Rebuild entries whose stat/content changed; drop deleted files."""
    root = root.resolve()
    files = index.get("files", {})
    texts: dict[str, str] = {}
    force_paths = force_paths or set()
    changed = bool(force_paths)
    status: dict = {}
    issues: list[dict] = []
    previous_issues = {issue.get("path") for issue in index.get("limitations", [])}
    had_limit = any(issue.get("reason") == "source-file-limit" for issue in index.get("limitations", []))
    current = {p.relative_to(root).as_posix() for p in iter_source_files(root, status=status)}
    has_limit = bool(status.get("truncated"))
    if has_limit:
        issues.append({"reason": "source-file-limit"})
    if had_limit != has_limit:
        changed = True
    for relative in list(files):
        if relative not in current:
            del files[relative]
            changed = True
            continue
        path = root / relative
        try:
            stat = path.stat()
            fingerprint = [stat.st_mtime_ns, stat.st_size]
        except OSError:
            del files[relative]
            changed = True
            issues.append({"reason": "source-stat-unavailable", "path": relative})
            continue
        if (files[relative].get("fingerprint") != fingerprint
                or relative in previous_issues or relative in force_paths):
            text, content_sha256, line_count = read_source(path, issues=issues, relative=relative)
            texts[relative] = text
            files[relative].update({
                "symbols": extract_symbols(text),
                "imports": extract_imports(text),
                "test": is_test_path(relative),
                "fingerprint": fingerprint,
                "content_sha256": content_sha256,
                "line_count": line_count,
            })
            changed = True
    for relative in current:
        if relative not in files:
            path = root / relative
            text, content_sha256, line_count = read_source(path, issues=issues, relative=relative)
            try:
                stat = path.stat()
                fingerprint = [stat.st_mtime_ns, stat.st_size]
            except OSError:
                issues.append({"reason": "source-stat-unavailable", "path": relative})
                continue
            texts[relative] = text
            files[relative] = {
                "symbols": extract_symbols(text),
                "imports": extract_imports(text),
                "test": is_test_path(relative),
                "fingerprint": list(fingerprint),
                "content_sha256": content_sha256,
                "line_count": line_count,
            }
            changed = True
    if changed or issues:
        _attach_relations(index, root, issues, texts=texts)
        return index, True
    return index, False


def refresh_index(root: Path, index: dict, *, force_paths: set[str] | None = None) -> dict:
    """Rebuild entries whose stat/content changed; drop deleted files."""
    updated, _ = _refresh_index(root, index, force_paths=force_paths)
    return updated


def get_index(root: Path, *, refresh: bool = True) -> dict:
    root = root.resolve()
    index = load_index(root)
    if index is None:
        index = build_index(root)
        save_index(root, index)
        return index
    if refresh:
        index, changed = _refresh_index(root, index)
        if changed:
            save_index(root, index)
    return index


def save_index(root: Path, index: dict) -> None:
    path = index_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(index, handle, indent=1)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Retrieval: ranked, reasoned, depth-bounded.
# ---------------------------------------------------------------------------

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_IDENTIFIER_WORD = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")


def _identifier_words(text: str) -> set[str]:
    return {word.casefold() for word in _IDENTIFIER_WORD.findall(text)}


def _symptom_matches(files: dict, symptom: str) -> tuple[dict[str, int], set[str]] | None:
    """Match a whole identifier more strongly than its constituent words."""
    names = {name.casefold() for name in _IDENTIFIER.findall(symptom)}
    words = _identifier_words(symptom)
    definitions: dict[str, int] = {}
    callers: set[str] = set()
    for path, info in files.items():
        score = 0
        for symbol in info.get("symbols", []):
            if len(symbol) >= 3 and symbol.casefold() in names:
                score = 8
                break
            parts = _identifier_words(symbol)
            if len(parts) >= 2 and parts <= words:
                score = 6
        if score:
            definitions[path] = score
            # Reverse references in the index are to the file as a whole.
            callers.update(info.get("callers", []))
    return (definitions, callers) if definitions else None


def rank_related(index: dict, target: str, *, symptom: str = "") -> list[dict]:
    """Rank related files, optionally boosting symptom definitions and references."""
    files = index.get("files", {})
    matches = _symptom_matches(files, symptom) if target in files and symptom.strip() else None
    return _rank_related(files, target, matches)


def _rank_related(
    files: dict, target: str, matches: tuple[dict[str, int], set[str]] | None = None
) -> list[dict]:
    info = files.get(target)
    if not info:
        return []
    scored: dict[str, dict] = {}

    def add(path: str, points: int, reason: str):
        if path == target or path not in files:
            return
        entry = scored.setdefault(path, {"path": path, "score": 0, "reasons": []})
        entry["score"] += points
        if reason not in entry["reasons"]:
            entry["reasons"].append(reason)

    for path in info.get("imported_by", []):
        add(path, 3, "imports-target")
    for path in info.get("callers", []):
        add(path, 2, "references-symbol")
    for path in info.get("tested_by", []):
        add(path, 3, "covers-target")
    for path in info.get("configured_by", []):
        add(path, 1, "configures-target")
    for path in info.get("co_changed", []):
        add(path, 2, "co-changed")
    same_dir = str(Path(target).parent)
    for path in files:
        if path != target and str(Path(path).parent) == same_dir:
            add(path, 1, "same-directory")
    if matches:
        definitions, callers = matches
        for path, points in definitions.items():
            add(path, points, "matches-symptom-symbol")
        for path in callers:
            add(path, 2, "references-symptom-file")
    ranked = sorted(scored.values(), key=lambda e: (-e["score"], e["path"]))
    for entry in ranked:
        entry["reasons"] = sorted(entry["reasons"])
    return ranked


def context_for(index: dict, changed: list[str], depth: str, *, symptom: str = "") -> dict:
    """Progressive disclosure: target -> dependency -> subsystem."""
    files = index.get("files", {})
    changed = [c for c in dict.fromkeys(changed) if c in files]
    related: dict[str, dict] = {}
    if depth in ("dependency", "subsystem"):
        matches = _symptom_matches(files, symptom) if changed and symptom.strip() else None
        changed_paths = set(changed)
        for target in changed:
            for entry in _rank_related(files, target, matches):
                if matches and entry["path"] in changed_paths:
                    continue
                current = related.setdefault(entry["path"], entry)
                if entry["score"] > current["score"]:
                    related[entry["path"]] = entry
    if depth == "subsystem":
        second_hop: dict[str, dict] = {}
        for entry in list(related.values())[:10]:
            for hop in _rank_related(files, entry["path"])[:5]:
                if hop["path"] not in related and hop["path"] not in changed:
                    hop = dict(hop, reasons=sorted(set(hop["reasons"]) | {"second-hop"}))
                    current = second_hop.setdefault(hop["path"], hop)
                    if hop["score"] > current["score"]:
                        second_hop[hop["path"]] = hop
        related.update(second_hop)
    ordered = list(changed)
    if depth != "target":
        ordered.extend(sorted(related, key=lambda p: (-related[p]["score"], p)))
    return {
        "depth": depth,
        "files": ordered[:60],
        "omitted_files": ordered[60:],
        "reasons": {path: related[path]["reasons"] for path in ordered if path in related},
    }


def _normalize_scout_target(root: Path, changed: str) -> str | None:
    candidate = Path(changed.replace("\\", "/"))
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve(strict=True)
        relative = resolved.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return None
    if not relative.parts or not resolved.is_file():
        return None
    return relative.as_posix()


def _line_window(lines: list[str], symptom: str, limit: int) -> tuple[int, int]:
    """Return a 1-based bounded window, centered near the first exact identifier."""
    count = min(len(lines), limit)
    if count <= 0:
        return 1, 0
    identifiers = {name.casefold() for name in _IDENTIFIER.findall(symptom) if len(name) >= 3}
    pattern = (re.compile(r"\b(?:" + "|".join(re.escape(name) for name in sorted(identifiers))
                          + r")\b", re.IGNORECASE) if identifiers else None)
    anchor = next((number for number, line in enumerate(lines)
                   if pattern and pattern.search(line)), 0)
    start = max(0, min(anchor - count // 3, len(lines) - count))
    return start + 1, start + count


def scout_context(root: Path, changed: list[str], *, symptom: str = "",
                  budget_lines: int = 400) -> dict:
    """Return a hash-bound, line-budgeted context read list for changed files."""
    if type(budget_lines) is not int or not 1 <= budget_lines <= MAX_SCOUT_LINES:
        raise ValueError(f"budget_lines must be between 1 and {MAX_SCOUT_LINES}")
    if not isinstance(symptom, str):
        raise ValueError("symptom must be a string")
    if not isinstance(changed, list) or not changed or len(changed) > MAX_SCOUT_TARGETS:
        raise ValueError(f"changed must contain between 1 and {MAX_SCOUT_TARGETS} paths")
    root = root.resolve()
    targets = []
    for changed_path in changed:
        if not isinstance(changed_path, str) or not changed_path:
            raise ValueError("changed paths must be non-empty strings")
        relative = _normalize_scout_target(root, changed_path)
        if relative is None:
            raise ValueError(f"changed path is unavailable or outside workspace: {changed_path}")
        if relative not in targets:
            targets.append(relative)
    if not targets:
        raise ValueError("at least one changed path is required")

    re_resolved: set[str] = set()
    index = None
    context = None
    snapshots: dict[str, tuple[list[str], str, int]] = {}
    unavailable: dict[str, str] = {}
    for attempt in range(2):
        index = get_index(root)
        missing = [path for path in targets if path not in index.get("files", {})]
        if missing:
            return {"status": "unavailable", "reason": "target-not-indexed",
                    "targets": targets, "missing_targets": missing,
                    "files": [], "reasons": {}, "dropped": [],
                    "line_budget": {"requested": budget_lines, "used": 0,
                                    "remaining": budget_lines, "enforced": True}}
        context = context_for(index, targets, "dependency", symptom=symptom)
        candidates = list(dict.fromkeys([*targets, *context["files"]]))
        snapshots = {}
        unavailable = {}
        stale: list[str] = []
        for relative in candidates:
            path = (root / relative).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                unavailable[relative] = "source-unavailable-or-outside-workspace"
                continue
            issues: list[dict] = []
            text, digest, line_count = read_source(path, issues=issues, relative=relative)
            if digest is None or line_count is None:
                unavailable[relative] = (issues[-1]["reason"] if issues else "source-unavailable")
                continue
            info = index["files"][relative]
            if (digest != info.get("content_sha256")
                    or line_count != info.get("line_count")):
                stale.append(relative)
            snapshots[relative] = (text.splitlines(), digest, line_count)
        if not stale:
            break
        re_resolved.update(stale)
        if attempt:
            return {"status": "unavailable", "reason": "source-changed-during-resolution",
                    "targets": targets, "stale_files": sorted(stale),
                    "files": [], "reasons": {}, "dropped": [],
                    "line_budget": {"requested": budget_lines, "used": 0,
                                    "remaining": budget_lines, "enforced": True}}
        refresh_index(root, index, force_paths=set(stale))
        save_index(root, index)

    if index is None or context is None:
        raise RuntimeError("scout could not build a repository index")
    unavailable_targets = [path for path in targets if path in unavailable]
    if unavailable_targets:
        return {"status": "unavailable", "reason": "changed-source-unavailable",
                "targets": targets, "unavailable": unavailable,
                "files": [], "reasons": {}, "dropped": [],
                "line_budget": {"requested": budget_lines, "used": 0,
                                "remaining": budget_lines, "enforced": True}}

    ordered = list(dict.fromkeys([*targets, *context["files"]]))
    reasons = dict(context.get("reasons", {}))
    for target in targets:
        reasons[target] = ["changed-target"]
    selected: list[dict] = []
    dropped: list[dict] = []
    remaining = budget_lines
    for relative in ordered:
        if relative in unavailable:
            dropped.append({"path": relative, "reason": unavailable[relative]})
            continue
        lines, digest, line_count = snapshots[relative]
        if not lines:
            dropped.append({"path": relative, "reason": "empty-source"})
            continue
        if remaining <= 0:
            dropped.append({"path": relative, "reason": "line-budget",
                            "omitted_lines": line_count})
            continue
        used = min(line_count, remaining)
        start_line, end_line = _line_window(lines, symptom, used)
        selected.append({"path": relative, "start_line": start_line,
                         "end_line": end_line, "lines": used,
                         "line_count": line_count, "sha256": digest,
                         "truncated": used < line_count})
        remaining -= used
        if used < line_count:
            dropped.append({"path": relative, "reason": "line-budget",
                            "omitted_lines": line_count - used})
    retrieval_omissions = context.get("omitted_files", [])
    for relative in retrieval_omissions[:MAX_SCOUT_TARGETS]:
        dropped.append({"path": relative, "reason": "retrieval-file-limit"})

    return {
        "status": "ok",
        "targets": targets,
        "files": selected,
        "reasons": {path: reasons.get(path, []) for path in ordered},
        "line_budget": {"requested": budget_lines, "used": budget_lines - remaining,
                        "remaining": remaining, "enforced": True},
        "dropped": dropped,
        "dropped_total": len(dropped) + max(0, len(retrieval_omissions) - MAX_SCOUT_TARGETS),
        "re_resolved": sorted(re_resolved),
        "index_limitations": index.get("limitations", []),
    }
