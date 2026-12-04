#!/usr/bin/env bash
# run-checks.sh — Quick verification script for GRAVITAS
# Run this as your "evidence" step after implementing changes.
#
# Usage: ./scripts/run-checks.sh [project-root]
#
# This script auto-detects the project type and runs appropriate checks.
# Exit code 0 = all checks passed. Non-zero = failures detected.

set -euo pipefail

PROJECT_ROOT="${1:-.}"
cd "$PROJECT_ROOT"

echo "=== GRAVITAS Verification Checks ==="
echo "Project root: $(pwd)"
echo ""

FAILED=0

# --- Detect project type and run checks ---

# Node.js / TypeScript
if [ -f "package.json" ]; then
    echo "--- Node.js project detected ---"

    if [ -f "tsconfig.json" ] && command -v npx &>/dev/null; then
        echo "Running type check..."
        if npx tsc --noEmit 2>&1; then
            echo "✓ Type check passed"
        else
            echo "✗ Type check failed"
            FAILED=1
        fi
    fi

    if command -v npm &>/dev/null && grep -q '"lint"' package.json; then
        echo "Running linter..."
        if npm run lint 2>&1; then
            echo "✓ Lint passed"
        else
            echo "✗ Lint failed"
            FAILED=1
        fi
    fi

    if command -v npm &>/dev/null && grep -q '"test"' package.json; then
        echo "Running tests..."
        if npm test 2>&1; then
            echo "✓ Tests passed"
        else
            echo "✗ Tests failed"
            FAILED=1
        fi
    fi

    if command -v npm &>/dev/null && grep -q '"build"' package.json; then
        echo "Running build..."
        if npm run build 2>&1; then
            echo "✓ Build passed"
        else
            echo "✗ Build failed"
            FAILED=1
        fi
    fi
fi

# Python
if [ -f "pyproject.toml" ] || [ -f "setup.py" ] || [ -f "requirements.txt" ]; then
    echo "--- Python project detected ---"

    PYTHON_CMD="python3"
    if [ -f ".venv/bin/python3" ]; then
        PYTHON_CMD=".venv/bin/python3"
    elif [ -f "venv/bin/python3" ]; then
        PYTHON_CMD="venv/bin/python3"
    elif ! command -v $PYTHON_CMD &>/dev/null; then
        PYTHON_CMD="python"
    fi

    if command -v $PYTHON_CMD &>/dev/null; then
        echo "Running syntax check..."
        if $PYTHON_CMD -m py_compile $(find . -name "*.py" -not -path "./.venv/*" -not -path "./venv/*" | head -20) 2>&1; then
            echo "✓ Syntax check passed"
        else
            echo "✗ Syntax check failed"
            FAILED=1
        fi
    fi

    if command -v pytest &>/dev/null; then
        echo "Running tests with pytest..."
        if pytest 2>&1; then
            echo "✓ Tests passed"
        else
            echo "✗ Tests failed"
            FAILED=1
        fi
    elif command -v $PYTHON_CMD &>/dev/null && [ -d "tests" ]; then
        echo "Running tests with unittest..."
        if $PYTHON_CMD -m unittest discover -s tests -v 2>&1; then
            echo "✓ Tests passed"
        else
            echo "✗ Tests failed"
            FAILED=1
        fi
    fi

    if command -v ruff &>/dev/null; then
        echo "Running linter..."
        if ruff check . 2>&1; then
            echo "✓ Lint passed"
        else
            echo "✗ Lint failed"
            FAILED=1
        fi
    fi
fi

# Rust
if [ -f "Cargo.toml" ]; then
    echo "--- Rust project detected ---"

    if command -v cargo &>/dev/null; then
        echo "Running cargo check..."
        if cargo check 2>&1; then
            echo "✓ Check passed"
        else
            echo "✗ Check failed"
            FAILED=1
        fi

        echo "Running tests..."
        if cargo test 2>&1; then
            echo "✓ Tests passed"
        else
            echo "✗ Tests failed"
            FAILED=1
        fi

        echo "Running clippy..."
        if cargo clippy -- -D warnings 2>&1; then
            echo "✓ Clippy passed"
        else
            echo "✗ Clippy failed"
            FAILED=1
        fi
    fi
fi

# Go
if [ -f "go.mod" ]; then
    echo "--- Go project detected ---"

    if command -v go &>/dev/null; then
        echo "Running go vet..."
        if go vet ./... 2>&1; then
            echo "✓ Vet passed"
        else
            echo "✗ Vet failed"
            FAILED=1
        fi

        echo "Running tests..."
        if go test ./... 2>&1; then
            echo "✓ Tests passed"
        else
            echo "✗ Tests failed"
            FAILED=1
        fi
    fi
fi

# Kotlin (Gradle / Android / Maven)
if [ -f "build.gradle.kts" ] || [ -f "settings.gradle.kts" ] || { [ -f "build.gradle" ] && find . -name "*.kt" -not -path "./.git/*" -print -quit 2>/dev/null | grep -q .; } || { [ -f "pom.xml" ] && find . -name "*.kt" -not -path "./.git/*" -print -quit 2>/dev/null | grep -q .; }; then
    echo "--- Kotlin project detected ---"

    if [ -x "./gradlew" ]; then
        GRADLE_CMD="./gradlew"
    elif command -v gradle &>/dev/null; then
        GRADLE_CMD="gradle"
    else
        GRADLE_CMD=""
    fi

    if [ -n "$GRADLE_CMD" ]; then
        if grep -q "detekt" build.gradle build.gradle.kts 2>/dev/null; then
            echo "Running detekt..."
            if $GRADLE_CMD detekt 2>&1; then
                echo "✓ Detekt passed"
            else
                echo "✗ Detekt failed"
                FAILED=1
            fi
        elif grep -q "ktlint" build.gradle build.gradle.kts 2>/dev/null; then
            echo "Running ktlintCheck..."
            if $GRADLE_CMD ktlintCheck 2>&1; then
                echo "✓ ktlintCheck passed"
            else
                echo "✗ ktlintCheck failed"
                FAILED=1
            fi
        fi

        echo "Running tests..."
        if grep -q "com.android" build.gradle build.gradle.kts 2>/dev/null || [ -f "AndroidManifest.xml" ] || [ -f "src/main/AndroidManifest.xml" ]; then
            if $GRADLE_CMD testDebugUnitTest 2>&1; then
                echo "✓ Tests passed"
            else
                echo "✗ Tests failed"
                FAILED=1
            fi
        elif $GRADLE_CMD test 2>&1; then
            echo "✓ Tests passed"
        else
            echo "✗ Tests failed"
            FAILED=1
        fi
    elif [ -f "pom.xml" ]; then
        echo "Running tests with Maven..."
        if [ -x "./mvnw" ]; then
            MVN_CMD="./mvnw"
        else
            MVN_CMD="mvn"
        fi
        if $MVN_CMD test 2>&1; then
            echo "✓ Tests passed"
        else
            echo "✗ Tests failed"
            FAILED=1
        fi
    else
        echo "✗ No Gradle wrapper/system Gradle or Maven wrapper found"
        FAILED=1
    fi
fi

# Swift (SwiftPM & Xcode)
if [ -f "Package.swift" ] || compgen -G "*.xcodeproj" >/dev/null || compgen -G "*.xcworkspace" >/dev/null; then
    echo "--- Swift project detected ---"

    if [ -f ".swiftlint.yml" ] && command -v swiftlint &>/dev/null; then
        echo "Running swiftlint..."
        if swiftlint lint --strict 2>&1; then
            echo "✓ Lint passed"
        else
            echo "✗ Lint failed"
            FAILED=1
        fi
    fi

    if [ -f "Package.swift" ]; then
        if command -v swift &>/dev/null; then
            echo "Running swift build..."
            if swift build 2>&1; then
                echo "✓ Build passed"
            else
                echo "✗ Build failed"
                FAILED=1
            fi

            echo "Running swift test..."
            if swift test 2>&1; then
                echo "✓ Tests passed"
            else
                echo "✗ Tests failed"
                FAILED=1
            fi
        else
            echo "✗ swift toolchain not found"
            FAILED=1
        fi
    else
        if command -v xcodebuild &>/dev/null && command -v python3 &>/dev/null; then
            SCHEME=$(xcodebuild -list -json 2>/dev/null | python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)
schemes = []
for section in ("project", "workspace"):
    schemes.extend(data.get(section, {}).get("schemes", []) or [])
for scheme in schemes:
    if "test" in scheme.lower():
        print(scheme)
        sys.exit(0)
if schemes:
    print(schemes[0])
' 2>/dev/null || true)
            if [ -n "$SCHEME" ]; then
                echo "Running xcodebuild test -scheme $SCHEME..."
                if xcodebuild test -scheme "$SCHEME" 2>&1; then
                    echo "✓ Tests passed"
                else
                    echo "✗ Tests failed"
                    FAILED=1
                fi
            else
                echo "✗ No discoverable Xcode scheme — cannot verify (no pass claimed)"
                FAILED=1
            fi
        else
            echo "✗ xcodebuild unavailable — cannot verify Xcode project (no pass claimed)"
            FAILED=1
        fi
    fi
fi

# Dart & Flutter (pubspec.yaml content decides which)
if [ -f "pubspec.yaml" ]; then
    if grep -qE "sdk:[[:space:]]*flutter" pubspec.yaml 2>/dev/null || grep -qE "^[[:space:]]*flutter:[[:space:]]*$" pubspec.yaml 2>/dev/null; then
        DART_TOOL="flutter"
        echo "--- Flutter project detected ---"
    else
        DART_TOOL="dart"
        echo "--- Dart project detected ---"
    fi

    if command -v $DART_TOOL &>/dev/null; then
        echo "Running $DART_TOOL analyze..."
        if $DART_TOOL analyze 2>&1; then
            echo "✓ Analyze passed"
        else
            echo "✗ Analyze failed"
            FAILED=1
        fi

        if find test -name "*_test.dart" -print -quit 2>/dev/null | grep -q .; then
            echo "Running $DART_TOOL test..."
            if $DART_TOOL test 2>&1; then
                echo "✓ Tests passed"
            else
                echo "✗ Tests failed"
                FAILED=1
            fi
        else
            echo "⚠ No *_test.dart under test/ — skipping test step"
        fi
    else
        echo "✗ $DART_TOOL toolchain not found"
        FAILED=1
    fi
fi

# --- Summary ---
echo ""
if [ $FAILED -eq 0 ]; then
    echo "=== All checks passed ==="
else
    echo "=== Some checks failed — see above ==="
    exit 1
fi
