#!/usr/bin/env python3
"""Build and clean-install the wheel and source distribution."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INSTALLED_CHECKER = ROOT / "scripts" / "check_installed_package.py"


def run(command: list[str]) -> None:
    subprocess.run(command, cwd=ROOT, check=True)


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
