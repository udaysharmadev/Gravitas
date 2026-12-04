#!/usr/bin/env python3
"""Gravitas verification runner.

Discovers project-declared validators (see gravitas_verify) instead of
assuming toolchains from language. Historical language->command chains are
kept only as a labeled last-resort fallback when discovery finds nothing.
"""
from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import sys
import argparse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "plugins" / "gravitas-antigravity" / "scripts"))

try:
    from gravitas_verify import discover_validators
    _DISCOVERY = True
except ModuleNotFoundError:
    _DISCOVERY = False

# Last-resort fallback only: used solely when discovery finds no
# project-declared validators. Never preferred over discovered commands.
# Per-project refinements live in fallback_command() below (Gradle wrapper
# vs system Gradle, Android vs JVM, SwiftPM vs Xcode, analyze-only when a
# Dart/Flutter project has no tests).
FALLBACK_CHAINS = {
    "typescript": "npx tsc --noEmit",
    "python": f'"{sys.executable}" -m pytest -q',
    "rust": "cargo test",
    "go": "go test ./...",
    "kotlin": "./gradlew test",
    "swift": "swift build && swift test",
    "dart": "dart analyze && dart test",
    "flutter": "flutter analyze && flutter test",
}


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _uses_flutter(cwd: Path) -> bool:
    """True when pubspec.yaml declares the Flutter SDK (see detect_project)."""
    text = _read_text(cwd / "pubspec.yaml")
    if re.search(r"sdk:\s*flutter\b", text):
        return True
    return bool(re.search(r"(?m)^\s*flutter:\s*$", text))


def _has_kotlin_sources(cwd: Path) -> bool:
    exclude = {".git", ".gradle", "build", "node_modules"}
    for ext in (".kt", ".kts"):
        for path in cwd.rglob(f"*{ext}"):
            try:
                relative_parts = path.relative_to(cwd).parts
            except ValueError:
                continue
            if not any(ex in relative_parts for ex in exclude):
                return True
    return False


def _is_android_project(cwd: Path) -> bool:
    if (cwd / "AndroidManifest.xml").exists():
        return True
    if (cwd / "src" / "main" / "AndroidManifest.xml").exists():
        return True
    for name in ("build.gradle", "build.gradle.kts"):
        if "com.android" in _read_text(cwd / name):
            return True
    return False


def _has_dart_tests(cwd: Path) -> bool:
    test_dir = cwd / "test"
    if not test_dir.is_dir():
        return False
    return any(test_dir.rglob("*_test.dart"))


def _discover_xcode_scheme(cwd: Path) -> str | None:
    """Discover an Xcode test scheme via `xcodebuild -list -json`.

    Prefers a test-sounding scheme; never guesses a scheme name. Returns
    None when xcodebuild is unavailable, the listing fails, or no scheme
    exists -- callers must report that honestly instead of faking a pass.
    """
    if not shutil.which("xcodebuild"):
        return None
    try:
        result = subprocess.run(
            ["xcodebuild", "-list", "-json"],
            cwd=cwd, capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    schemes: list[str] = []
    for section in ("project", "workspace"):
        schemes.extend(data.get(section, {}).get("schemes", []) or [])
    if not schemes:
        return None
    for scheme in schemes:
        if "test" in scheme.lower():
            return scheme
    return schemes[0]


def detect_language() -> str:
    cwd = Path.cwd()
    checks = [
        ("typescript", "tsconfig.json"),
        ("python", "pyproject.toml"),
        ("python", "setup.py"),
        ("rust", "Cargo.toml"),
        ("go", "go.mod"),
        # Kotlin before Java: build.gradle.kts / settings.gradle.kts imply
        # Kotlin; build.gradle / pom.xml imply Kotlin when .kt sources exist.
        ("kotlin", "build.gradle.kts"),
        ("kotlin", "settings.gradle.kts"),
        ("java", "pom.xml"),
        ("java", "build.gradle"),
        ("swift", "Package.swift"),
        ("ruby", "Gemfile"),
        ("php", "composer.json"),
    ]
    for lang, marker in checks:
        if (cwd / marker).exists():
            if lang == "java" and _has_kotlin_sources(cwd):
                return "kotlin"
            return lang
    # Glob markers: (cwd / "*.sln").exists() never matches a glob, so use
    # Path.glob instead -- at the root and recursively.
    if list(cwd.glob("*.sln")) or list(cwd.glob("*.csproj")):
        return "csharp"
    if list(cwd.glob("*.xcodeproj")) or list(cwd.glob("*.xcworkspace")):
        return "swift"
    if (cwd / "pubspec.yaml").exists():
        return "flutter" if _uses_flutter(cwd) else "dart"
    return "unknown"


def fallback_command(language: str, cwd: Path | None = None) -> str | list[str] | None:
    """Refined last-resort fallback for a language, or None.

    None means there is no honest fallback for this project (e.g. an
    Xcode-only project with no discoverable scheme/toolchain) -- the
    caller must report FAIL, not invent a command.
    """
    cwd = cwd or Path.cwd()
    if language == "kotlin":
        if (cwd / "gradlew").exists():
            wrapper = "./gradlew"
        elif (cwd / "pom.xml").exists():
            if (cwd / "mvnw").exists():
                return "./mvnw test"
            if shutil.which("mvn"):
                return "mvn test"
            return None
        elif shutil.which("gradle"):
            wrapper = "gradle"
        else:
            return None
        if _is_android_project(cwd):
            return f"{wrapper} testDebugUnitTest"
        return f"{wrapper} test"
    if language == "swift":
        if (cwd / "Package.swift").exists():
            command = "swift build && swift test"
            if (cwd / ".swiftlint.yml").exists() and shutil.which("swiftlint"):
                command = "swiftlint lint --strict && " + command
            return command
        if list(cwd.glob("*.xcodeproj")) or list(cwd.glob("*.xcworkspace")):
            scheme = _discover_xcode_scheme(cwd)
            if scheme is None:
                return None
            return ["xcodebuild", "test", "-scheme", scheme]
        return None
    if language in ("dart", "flutter"):
        tool = "flutter" if language == "flutter" else "dart"
        if _has_dart_tests(cwd):
            return f"{tool} analyze && {tool} test"
        # No *_test.dart under test/: analyze only, test step skipped.
        return f"{tool} analyze"
    return FALLBACK_CHAINS.get(language)


def _command_display(command: str | list[str] | list[list[str]]) -> str:
    """Render commands for humans without changing argv boundaries."""
    if isinstance(command, str):
        return command
    commands = [command] if command and isinstance(command[0], str) else command
    return " && ".join(shlex.join(argv) for argv in commands)


def run_verification(command: str | list[str] | list[list[str]]) -> tuple[bool, str]:
    """Run the verification command and return (success, output).

    Structured commands keep discovered argv intact. The legacy string form
    remains for explicit ``--cmd`` overrides and historical fallback chains.
    """
    try:
        if isinstance(command, str):
            commands = [shlex.split(cmd.strip()) for cmd in command.split("&&") if cmd.strip()]
        elif isinstance(command, list) and command and all(isinstance(part, str) for part in command):
            commands = [command]
        elif isinstance(command, list) and all(
                isinstance(argv, list) and argv and all(isinstance(part, str) for part in argv)
                for argv in command):
            commands = command
        else:
            return False, "ERROR: verification command must be a string or non-empty argv list"
        full_output = ""
        for argv in commands:
            result = subprocess.run(argv, capture_output=True, text=True, timeout=300)
            full_output += result.stdout + result.stderr
            if result.returncode != 0:
                return False, full_output
        return True, full_output
    except subprocess.TimeoutExpired:
        return False, "ERROR: verification timed out after 300 seconds"
    except Exception as e:
        return False, f"ERROR: {e}"


def main():
    parser = argparse.ArgumentParser(description="Gravitas verification runner")
    parser.add_argument("--lang", help="Override language detection")
    parser.add_argument("--cmd", help="Override verification command")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    args = parser.parse_args()

    language = args.lang or detect_language()

    if args.cmd:
        command = args.cmd
        provenance = "explicit --cmd"
    else:
        catalog = discover_validators(Path.cwd()) if _DISCOVERY else {"validators": []}
        tests = [v for v in catalog["validators"] if v["kind"] == "test"]
        if tests:
            command = [list(v["command"]) for v in tests]
            provenance = "discovered: " + ", ".join(v["id"] for v in tests)
        else:
            command = fallback_command(language)
            if command is None:
                print(f"VERDICT: FAIL -- no validators discovered for '{language}'")
                if language == "swift":
                    print("Xcode project with no discoverable scheme or no "
                          "xcodebuild toolchain available; nothing was run.")
                print("Specify --cmd to run verification manually.")
                sys.exit(1)
            provenance = f"fallback chain for {language} (no project-declared validators found)"
            if (language in ("dart", "flutter") and isinstance(command, str)
                    and "test" not in command):
                provenance += "; test step skipped (no *_test.dart under test/)"

    command_text = _command_display(command)
    print(f"Language: {language}")
    print(f"Command:  {command_text}")
    print(f"Source:   {provenance}")
    print("Running...")
    print("-" * 60)

    success, output = run_verification(command)

    print(output)
    print("-" * 60)

    if args.json:
        result = {
            "language": language,
            "command": command_text,
            "success": success,
            "output": output,
            "verdict": "PASS" if success else "FAIL",
        }
        print(json.dumps(result, indent=2))
    else:
        if success:
            print("VERDICT: PASS")
        else:
            print("VERDICT: FAIL -- see output above")

    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
