"""Manage only files created by Gravitas project initialization."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path, PurePosixPath

MANIFEST = ".gravitas/managed-files.json"
SKILLS = ("gravitas", "gravitas-highstakes", "gravitas-python", "gravitas-typescript", "gravitas-go", "gravitas-rust")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_path(root: Path, relative: str) -> Path:
    path = PurePosixPath(relative)
    if (not path.parts or path.as_posix() != relative or path.is_absolute() or ".." in path.parts
            or "\\" in relative or ":" in relative):
        raise ValueError(f"unsafe path: {relative}")
    target = root
    for part in path.parts:
        target = target / part
        if target.is_symlink():
            raise ValueError(f"symlink is not managed: {relative}")
    return target


def source_for(relative: str, api: str, kind: str = "template") -> str | None:
    parts = PurePosixPath(relative).parts
    if relative == "AGENTS.md" and kind == "instructions":
        return "adapters/opencode/AGENTS-snippet.md"
    if kind != "template":
        return None
    if (len(parts) >= 4 and parts[0] in (".agents", ".claude")
            and parts[1] == "skills" and parts[2] in SKILLS):
        return "/".join(("skills", *parts[2:]))
    if len(parts) == 3 and parts[:2] == (".opencode", "agents") and parts[2].endswith(".md"):
        return "adapters/opencode/agents/" + parts[2]
    if relative == ".opencode/plugins/gravitas.js":
        return "adapters/opencode/plugin/" + ("gravitas-v2.js" if api == "v2" else "gravitas.js")
    if relative == ".opencode/plugins/gravitas-core.mjs":
        return "adapters/opencode/plugin/gravitas-core.mjs"
    return None


def render_source(data: bytes, kind: str) -> bytes:
    """Render generated instructions with the host's text-file newlines."""
    if kind != "instructions":
        return data
    normalized = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    body = normalized.replace(b"\n", os.linesep.encode("ascii"))
    return b"# Project Instructions" + os.linesep.encode("ascii") * 2 + body


def load_manifest(root: Path) -> dict:
    path = safe_path(root, MANIFEST)
    if not path.exists():
        return {}
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("version") != 1 or not isinstance(document.get("files"), dict):
        raise ValueError("invalid managed files manifest")
    for relative, entry in document["files"].items():
        safe_path(root, relative)
        if (not isinstance(entry, dict) or entry.get("api") not in ("v1", "v2")
                or entry.get("kind", "template") not in ("template", "instructions")
                or not source_for(relative, entry["api"], entry.get("kind", "template"))
                or not isinstance(entry.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
            raise ValueError("invalid managed files entry")
    return document["files"]


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode if path.exists() else None
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            os.chmod(name, mode)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def save_manifest(root: Path, files: dict) -> None:
    path = safe_path(root, MANIFEST)
    if files:
        write_atomic(path, (json.dumps({"version": 1, "files": files}, indent=2, sort_keys=True) + "\n").encode())
    elif path.exists():
        path.unlink()


def record_initialized(root: Path, results: list[dict]) -> None:
    files = load_manifest(root)
    changed = False
    for result in results:
        for name in result.get("installed", []):
            relative = Path(name).relative_to(root).as_posix()
            api = result.get("plugin_api", "v1")
            if not source_for(relative, api):
                continue  # Shared configuration and task contracts belong to the project.
            path = safe_path(root, relative)
            files[relative] = {"api": api, "sha256": digest(path.read_bytes())}
            changed = True
        for name in result.get("managed_files", []):
            relative = Path(name).relative_to(root).as_posix()
            if relative != "AGENTS.md":
                raise ValueError(f"unexpected managed file: {relative}")
            path = safe_path(root, relative)
            files[relative] = {"api": "v1", "kind": "instructions", "sha256": digest(path.read_bytes())}
            changed = True
    if changed:
        save_manifest(root, files)


def manage(root: Path, source_root: Path, operation: str, *, apply: bool = False) -> dict:
    if operation not in ("upgrade", "uninstall"):
        raise ValueError("unknown operation")
    root = root.resolve()
    files = load_manifest(root)
    actions, skipped = [], []
    for relative, entry in sorted(files.copy().items()):
        path = safe_path(root, relative)
        if not path.is_file():
            if operation == "uninstall" and not path.exists():
                actions.append({"path": relative, "action": "forget missing"})
                if apply:
                    del files[relative]
                continue
            skipped.append({"path": relative, "reason": "missing"})
            continue
        if digest(path.read_bytes()) != entry["sha256"]:
            skipped.append({"path": relative, "reason": "modified"})
            continue
        if operation == "uninstall":
            actions.append({"path": relative, "action": "remove"})
            if apply:
                path.unlink()
                del files[relative]
        elif operation == "upgrade":
            source = safe_path(source_root, source_for(relative, entry["api"], entry.get("kind", "template")))
            if not source.is_file():
                skipped.append({"path": relative, "reason": "source missing"})
                continue
            data = render_source(source.read_bytes(), entry.get("kind", "template"))
            if digest(data) == entry["sha256"]:
                continue
            actions.append({"path": relative, "action": "replace"})
            if apply:
                write_atomic(path, data)
                files[relative] = {**entry, "sha256": digest(data)}
    if apply and actions:
        save_manifest(root, files)
    result = {"ok": True, "operation": operation, "applied": apply, "actions": actions,
              "skipped": skipped, "managed": len(files),
              "note": "Project configuration, contracts and untracked files are preserved."}
    if not files and not actions:
        result["reason"] = "No managed files recorded; older installs require manual review."
    return result
