#!/usr/bin/env python3
"""Gravitas project detector.

Detects the project language and discovers project-declared validators
(see gravitas_verify). Never assumes toolchains from language alone.
"""
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "plugins" / "gravitas-antigravity" / "scripts"))

try:
    from gravitas_verify import discover_validators
    _DISCOVERY = True
except ModuleNotFoundError:
    _DISCOVERY = False


LANGUAGE_MARKERS = {
    "typescript": ["tsconfig.json", "package.json"],
    "python": ["pyproject.toml", "setup.py", "requirements.txt", "poetry.lock"],
    "rust": ["Cargo.toml"],
    "go": ["go.mod"],
    # Kotlin is checked before Java: a Gradle/Maven project with .kt/.kts
    # sources is Kotlin, not Java. build.gradle.kts / settings.gradle.kts
    # alone already imply Kotlin (Kotlin DSL); build.gradle / pom.xml only
    # imply Kotlin when .kt/.kts sources exist (see detect_language).
    "kotlin": ["build.gradle.kts", "settings.gradle.kts"],
    "java": ["pom.xml", "build.gradle"],
    "csharp": ["*.csproj", "*.sln"],
    "swift": ["Package.swift", "*.xcodeproj", "*.xcworkspace"],
    # pubspec.yaml covers both: detect_language distinguishes Flutter from
    # pure Dart by the pubspec content (flutter: / sdk: flutter).
    "flutter": ["pubspec.yaml"],
    "dart": ["pubspec.yaml"],
    "ruby": ["Gemfile"],
    "php": ["composer.json"],
}

TEST_MARKERS = {
    "typescript": ["vitest.config", "jest.config", "*.test.ts", "*.spec.ts"],
    "python": ["pytest.ini", "conftest.py", "tests/"],
    "rust": ["tests/"],
    "go": ["*_test.go"],
    "java": ["src/test/"],
    "kotlin": ["src/test/", "src/commonTest/", "*Test.kt"],
    "swift": ["Tests/", "*Tests.swift"],
    "dart": ["test/", "*_test.dart", "integration_test/"],
    "flutter": ["test/", "*_test.dart", "integration_test/"],
}

# Directories never counted as source (build outputs, dependency caches).
EXCLUDE_DIRS = {
    "node_modules", ".git", "__pycache__", "target", "dist", "build",
    ".gradle", ".build", "DerivedData", ".swiftpm", ".dart_tool",
    ".symlinks", "Pods",
}


def _is_excluded(path: Path, root: Path) -> bool:
    """True when ``path`` sits under an excluded directory inside ``root``."""
    try:
        relative_parts = path.relative_to(root).parts
    except ValueError:
        return True
    return any(ex in relative_parts for ex in EXCLUDE_DIRS)


def _has_kotlin_sources(root: Path) -> bool:
    """True when .kt/.kts sources exist outside excluded build dirs."""
    for ext in (".kt", ".kts"):
        for path in root.rglob(f"*{ext}"):
            if not _is_excluded(path, root):
                return True
    return False


def _uses_flutter(root: Path) -> bool:
    """True when pubspec.yaml declares the Flutter SDK.

    A `flutter:` key under dependencies (usually `sdk: flutter`) means the
    package is a Flutter package; anything else with a pubspec.yaml is
    pure Dart.
    """
    pubspec = root / "pubspec.yaml"
    try:
        text = pubspec.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    if re.search(r"sdk:\s*flutter\b", text):
        return True
    return bool(re.search(r"(?m)^\s*flutter:\s*$", text))


def _marker_matches(root: Path, marker: str) -> bool:
    """True when a marker matches at the root or recursively.

    Glob markers ("*.csproj", "*.xcodeproj", ...) match at any depth
    outside excluded directories (including the root itself); plain
    markers are root-level files/dirs.
    """
    if marker.startswith("*"):
        return any(not _is_excluded(path, root) for path in root.rglob(marker))
    return (root / marker).exists()


def detect_language(root: Path) -> str:
    for lang, markers in LANGUAGE_MARKERS.items():
        for marker in markers:
            if not _marker_matches(root, marker):
                continue
            if lang == "java" and marker in ("pom.xml", "build.gradle"):
                # Gradle/Maven + Kotlin sources => Kotlin, not Java.
                if _has_kotlin_sources(root):
                    return "kotlin"
            if lang in ("flutter", "dart") and marker == "pubspec.yaml":
                return "flutter" if _uses_flutter(root) else "dart"
            return lang
    return "unknown"


def has_tests(root: Path, language: str) -> bool:
    """True when test markers for the language (or generic test dirs) exist."""
    for marker in TEST_MARKERS.get(language, []):
        if _marker_matches(root, marker):
            return True
    return (
        (root / "tests").exists()
        or (root / "test").exists()
        or (root / "spec").exists()
    )


def count_source_files(root: Path, language: str) -> int:
    extensions = {
        "typescript": [".ts", ".tsx"],
        "python": [".py"],
        "rust": [".rs"],
        "go": [".go"],
        "java": [".java"],
        "kotlin": [".kt", ".kts"],
        "csharp": [".cs"],
        "swift": [".swift"],
        "dart": [".dart"],
        "flutter": [".dart"],
        "ruby": [".rb"],
        "php": [".php"],
    }.get(language, [])

    count = 0
    for ext in extensions:
        for path in root.rglob(f"*{ext}"):
            if not _is_excluded(path, root):
                count += 1
    return count


def suggest_budget(source_count: int, has_tests: bool) -> str:
    if source_count < 10:
        return "eco"
    elif source_count < 50:
        return "balanced"
    elif source_count < 200:
        return "balanced"
    else:
        return "deep"


def main():
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()

    language = detect_language(root)
    source_count = count_source_files(root, language)
    has_tests_flag = has_tests(root, language)
    catalog = discover_validators(root) if _DISCOVERY else {"validators": [], "ci": []}
    suggested_budget = suggest_budget(source_count, has_tests_flag)

    result = {
        "language": language,
        "source_files": source_count,
        "has_tests": has_tests_flag,
        "validators": catalog["validators"],
        "ci": catalog.get("ci", []),
        "suggested_budget": suggested_budget,
        "root": str(root),
    }

    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
