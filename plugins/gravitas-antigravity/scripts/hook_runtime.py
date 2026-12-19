"""Select a Python interpreter with the runtime schema dependency for hooks."""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path


def _configure_utf8_stdio() -> None:
    """Ensure hook stdio uses UTF-8 on Windows instead of the legacy ANSI code page."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def ensure_jsonschema_runtime() -> None:
    """Re-exec this hook with another installed Python if needed.

    On Windows, the ``python3`` App Execution Alias may select a separate
    interpreter from the ``python`` command. Evidence validation needs
    jsonschema, so select an installed interpreter that can import it without
    paying the eager import cost on hook paths that never validate schemas.
    """
    _configure_utf8_stdio()
    if "jsonschema" in sys.modules:
        return
    spec = importlib.util.find_spec("jsonschema")
    if spec is not None and spec.origin is not None:
        return

    candidates: list[tuple[str, tuple[str, ...]]] = []
    venv = os.environ.get("VIRTUAL_ENV")
    if venv:
        venv_python = Path(venv) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if venv_python.is_file():
            candidates.append((str(venv_python), ()))
    if os.name == "nt":
        candidates.extend((("python", ()), ("py", ("-3",))))
    else:
        candidates.extend((("python3", ()), ("python", ())))

    home = Path.home()
    rel_py = Path("Scripts/python.exe") if os.name == "nt" else Path("bin/python")
    well_known = [
        home / ".gravitas" / "venv" / rel_py,
        home / ".local" / "share" / "uv" / "tools" / "gravitas-agent-runtime" / rel_py,
        home / ".local" / "share" / "uv" / "tools" / "gravitas" / rel_py,
        home / ".local" / "pipx" / "venvs" / "gravitas-agent-runtime" / rel_py,
        home / ".local" / "pipx" / "venvs" / "gravitas" / rel_py,
    ]
    if os.name != "nt":
        well_known.extend([
            home / ".local" / "bin" / "python3",
            Path("/opt/homebrew/bin/python3"),
            Path("/usr/local/bin/python3"),
        ])
    for path in well_known:
        if path.is_file():
            candidates.append((str(path), ()))

    current = Path(sys.executable).resolve()
    seen: set[tuple[Path, tuple[str, ...]]] = set()
    for name, prefix in candidates:
        executable = name if Path(name).is_absolute() else shutil.which(name)
        if not executable:
            continue
        try:
            resolved = Path(executable).resolve()
        except OSError:
            resolved = Path(executable)
        if resolved == current or (resolved, prefix) in seen:
            continue
        seen.add((resolved, prefix))
        probe = subprocess.run(
            [executable, *prefix, "-c", "import jsonschema"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if probe.returncode == 0:
            script = str(Path(sys.argv[0]).resolve())
            command = [executable, *prefix, script, *sys.argv[1:]]
            if os.name == "nt":
                # Use subprocess/CreateProcess argument quoting on Windows;
                # os.execvpe can split executable paths containing spaces.
                result = subprocess.run(command, env=os.environ.copy(), check=False)
                raise SystemExit(result.returncode)
            os.execvpe(executable, command, os.environ.copy())
            return

    sys.stderr.write(
        "Gravitas hooks need the 'jsonschema' package. Install it for the Python "
        "interpreter used by Antigravity or make a Python with jsonschema available on PATH.\n"
    )
