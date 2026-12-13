#!/usr/bin/env python3
"""Build, install, repeat-install, and uninstall both distributions."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INSTALLED_CHECKER = ROOT / "scripts" / "check_installed_package.py"


def run(command: list[str], *, cwd: Path = ROOT) -> None:
    subprocess.run(command, cwd=cwd, check=True)


def venv_python(venv: Path, *, windows: bool | None = None) -> Path:
    if windows is None:
        windows = os.name == "nt"
    if windows:
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def check_artifacts(artifacts: Path, temporary_root: Path) -> None:
    wheels = sorted(artifacts.glob("*.whl"))
    sdists = sorted(artifacts.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise RuntimeError(
            f"expected exactly one wheel and one sdist in {artifacts}, "
            f"found {len(wheels)} wheels and {len(sdists)} sdists"
        )

    for artifact in (*wheels, *sdists):
        venv = temporary_root / f"venv-{artifact.name}"
        run([sys.executable, "-m", "venv", str(venv)])
        python = venv_python(venv)
        run([str(python), "-m", "pip", "install", str(artifact)])
        run([str(python), str(INSTALLED_CHECKER)])
        run([
            str(python), "-m", "pip", "install", "--force-reinstall", "--no-deps",
            str(artifact),
        ])
        run([str(python), str(INSTALLED_CHECKER)])
        run([str(python), "-m", "pip", "uninstall", "--yes", "gravitas-agent-runtime"])
        assert_uninstalled(python, temporary_root)


def assert_uninstalled(python: Path, temporary_root: Path) -> None:
    probe = "\n".join((
        "import importlib.util",
        "from importlib.metadata import PackageNotFoundError, distribution",
        "import json",
        "import os",
        "import sysconfig",
        "from pathlib import Path",
        "scripts = Path(sysconfig.get_path('scripts'))",
        "executable = 'gravitas.exe' if os.name == 'nt' else 'gravitas'",
        "runtime = Path(sysconfig.get_path('data')) / 'share' / 'gravitas'",
        "remaining_assets = [str(path) for path in runtime.rglob('*') if path.is_file()] if runtime.is_dir() else []",
        "try:",
        "    distribution('gravitas-agent-runtime')",
        "    installed_distribution = True",
        "except PackageNotFoundError:",
        "    installed_distribution = False",
        "result = {'distribution': installed_distribution, 'module': importlib.util.find_spec('gravitas_cli'), 'cli': (scripts / executable).exists(), 'assets': remaining_assets}",
        "print(json.dumps(result, sort_keys=True, default=str))",
        "if result['distribution'] or result['module'] is not None or result['cli'] or result['assets']:",
        "    raise SystemExit('package files remain after pip uninstall')",
    ))
    blank = temporary_root / "uninstalled-probe"
    blank.mkdir(exist_ok=True)
    result = subprocess.run(
        [str(python), "-I", "-c", probe], cwd=blank, capture_output=True,
        text=True, check=False, timeout=60,
    )
    if result.returncode:
        raise RuntimeError(
            f"uninstall verification failed ({result.returncode}): "
            f"{result.stdout}{result.stderr}"
        )
    print("PASS uninstalled package: " + result.stdout.strip())


def main() -> int:
    with tempfile.TemporaryDirectory(
        prefix="gravitas-package.", dir=os.environ.get("RUNNER_TEMP") or None
    ) as directory:
        temporary_root = Path(directory)
        artifacts = temporary_root / "artifacts"
        run([sys.executable, "-m", "build", "--outdir", str(artifacts)])
        check_artifacts(artifacts, temporary_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
