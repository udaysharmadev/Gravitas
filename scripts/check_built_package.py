#!/usr/bin/env python3
"""Build, install, repeat-install, and uninstall both distributions."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parents[1]
INSTALLED_CHECKER = ROOT / "scripts" / "check_installed_package.py"
BASELINE_COMMIT = "d10117b48053cd9dc1d39c1b6c53678d5320df72"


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
        venv = temporary_root / ("clean-wheel" if artifact.suffix == ".whl" else "clean-sdist")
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


def extract_source(archive: Path, destination: Path) -> None:
    """Extract only regular files and directories from the pinned Git archive."""
    destination.mkdir()
    with tarfile.open(archive) as source:
        for member in source:
            relative = PurePosixPath(member.name)
            if (relative.is_absolute() or ".." in relative.parts or
                    "\\" in member.name or ":" in member.name):
                raise RuntimeError(f"unsafe archive path: {member.name}")
            target = destination.joinpath(*relative.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(member) as stream, target.open("wb") as output:
                    shutil.copyfileobj(stream, output)
            else:
                raise RuntimeError(f"unsupported archive entry: {member.name}")


def check_baseline_install(python: Path, blank: Path) -> None:
    executable = python.parent / ("gravitas.exe" if os.name == "nt" else "gravitas")
    env = {**os.environ, "PYTHONPATH": "", "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run([str(executable), "doctor"], cwd=blank, env=env,
                            capture_output=True, text=True, check=True, timeout=60)
    if json.loads(result.stdout).get("mode") != "installed":
        raise RuntimeError("baseline CLI did not use installed assets")


def check_upgrade(artifacts: Path, temporary_root: Path) -> None:
    """Exercise the distribution rename and rollback using local artifacts only."""
    archive = temporary_root / "baseline.tar"
    run(["git", "archive", "--format=tar", "--output", str(archive), BASELINE_COMMIT])
    source = temporary_root / "baseline-source"
    extract_source(archive, source)
    built = temporary_root / "baseline-artifacts"
    run([sys.executable, "-m", "build", "--wheel", "--outdir", str(built)], cwd=source)
    baseline, = built.glob("*.whl")
    if not baseline.name.startswith("gravitas-4.0.0-"):
        raise RuntimeError(f"unexpected baseline artifact: {baseline.name}")
    blank = temporary_root / "upgrade-probe"
    blank.mkdir()
    for artifact in (*sorted(artifacts.glob("*.whl")), *sorted(artifacts.glob("*.tar.gz"))):
        venv = temporary_root / ("upgrade-wheel" if artifact.suffix == ".whl" else "upgrade-sdist")
        run([sys.executable, "-m", "venv", str(venv)])
        python = venv_python(venv)
        run([str(python), "-m", "pip", "install", str(baseline)])
        check_baseline_install(python, blank)
        # The distributions share CLI and asset paths; remove the old owner first.
        run([str(python), "-m", "pip", "uninstall", "--yes", "gravitas"])
        assert_uninstalled(python, temporary_root)
        run([str(python), "-m", "pip", "install", str(artifact)])
        run([str(python), str(INSTALLED_CHECKER)])
        run([str(python), "-m", "pip", "uninstall", "--yes", "gravitas-agent-runtime"])
        assert_uninstalled(python, temporary_root)
        run([str(python), "-m", "pip", "install", str(baseline)])
        check_baseline_install(python, blank)
        run([str(python), "-m", "pip", "uninstall", "--yes", "gravitas"])
        assert_uninstalled(python, temporary_root)
        print(f"PASS baseline upgrade and rollback: {artifact.name}")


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
        "try:",
        "    distribution('gravitas')",
        "    legacy_distribution = True",
        "except PackageNotFoundError:",
        "    legacy_distribution = False",
        "result = {'distribution': installed_distribution, 'legacy': legacy_distribution, 'module': importlib.util.find_spec('gravitas_cli'), 'management_module': importlib.util.find_spec('gravitas_manage'), 'cli': (scripts / executable).exists(), 'assets': remaining_assets}",
        "print(json.dumps(result, sort_keys=True, default=str))",
        "if result['distribution'] or result['legacy'] or result['module'] is not None or result['management_module'] is not None or result['cli'] or result['assets']:",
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
        check_upgrade(artifacts, temporary_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
