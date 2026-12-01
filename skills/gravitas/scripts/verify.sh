#!/bin/bash

# GRAVITAS Verification Script
# Runs the full verification chain for the current project
# Output: VERDICT: PASS or VERDICT: FAIL
#
# Usage: bash skills/gravitas/scripts/verify.sh
#        bash skills/gravitas/scripts/verify.sh --lang typescript
#        bash skills/gravitas/scripts/verify.sh --coverage

set -e

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

PASS=0
FAIL=0
FAILURES=""

log_pass() { echo -e "${GREEN}✓${NC} $1"; PASS=$((PASS + 1)); }
log_fail() { echo -e "${RED}✗${NC} $1"; FAIL=$((FAIL + 1)); FAILURES="$FAILURES\n  - $1"; }
log_info() { echo -e "${BLUE}→${NC} $1"; }
log_warn() { echo -e "${YELLOW}⚠${NC} $1"; }

# ============================================================
# Language Detection
# ============================================================

detect_language() {
  if [ -f "tsconfig.json" ] || [ -f "package.json" ]; then
    if grep -q "vitest\|jest\|mocha" package.json 2>/dev/null; then
      echo "typescript"
      return
    fi
  fi
  if [ -f "pyproject.toml" ] || [ -f "setup.py" ] || [ -f "requirements.txt" ]; then
    echo "python"
    return
  fi
  if [ -f "Cargo.toml" ]; then
    echo "rust"
    return
  fi
  if [ -f "go.mod" ]; then
    echo "go"
    return
  fi
  # Kotlin before Java: a Gradle/Maven project with .kt/.kts sources is
  # Kotlin, not Java. build.gradle.kts / settings.gradle.kts imply Kotlin.
  if [ -f "build.gradle.kts" ] || [ -f "settings.gradle.kts" ]; then
    echo "kotlin"
    return
  fi
  if [ -f "pom.xml" ] || [ -f "build.gradle" ]; then
    if find . -name "*.kt" -not -path "./.git/*" -print -quit 2>/dev/null | grep -q .; then
      echo "kotlin"
      return
    fi
    echo "java"
    return
  fi
  if [ -f "Package.swift" ] || compgen -G "*.xcodeproj" >/dev/null || compgen -G "*.xcworkspace" >/dev/null; then
    echo "swift"
    return
  fi
  if [ -f "pubspec.yaml" ]; then
    if grep -qE "sdk:[[:space:]]*flutter" pubspec.yaml 2>/dev/null || grep -qE "^[[:space:]]*flutter:[[:space:]]*$" pubspec.yaml 2>/dev/null; then
      echo "flutter"
    else
      echo "dart"
    fi
    return
  fi
  if compgen -G "*.csproj" >/dev/null || compgen -G "*.sln" >/dev/null; then
    echo "csharp"
    return
  fi
  if [ -f "Gemfile" ]; then
    echo "ruby"
    return
  fi
  echo "unknown"
}

LANG="${1:-}"
if [ -z "$LANG" ]; then
  LANG=$(detect_language)
fi

echo ""
echo "╔══════════════════════════════════════════════╗"
echo "║         GRAVITAS VERIFICATION ENGINE          ║"
echo "╚══════════════════════════════════════════════╝"
echo ""
log_info "Language: $LANG"
echo ""

# ============================================================
# TypeScript
# ============================================================

verify_typescript() {
  log_info "Running TypeScript verification chain..."
  echo ""

  # Type check
  log_info "Step 1/3: Type check (tsc --noEmit)"
  if output=$(tsc --noEmit 2>&1); then
    log_pass "Type check: clean"
  else
    log_fail "Type check FAILED"
    echo "$output" | head -20
  fi

  # Lint
  log_info "Step 2/3: Lint (eslint)"
  if [ -f ".eslintrc*" ] || [ -f "eslint.config*" ]; then
    if output=$(npx eslint . --max-warnings 0 2>&1); then
      log_pass "Lint: clean (0 warnings)"
    else
      log_fail "Lint FAILED"
      echo "$output" | head -20
    fi
  else
    log_warn "No ESLint config found — skipping lint"
  fi

  # Tests
  log_info "Step 3/3: Tests"
  if command -v vitest &>/dev/null || npx vitest --version &>/dev/null 2>&1; then
    if output=$(npx vitest run --reporter=verbose 2>&1); then
      # Extract test counts
      passed=$(echo "$output" | grep -E "Tests:.*passed" | tail -1)
      log_pass "Tests: $passed"
      echo "$output" | tail -10
    else
      log_fail "Tests FAILED"
      echo "$output" | tail -30
    fi
  elif [ -f "package.json" ] && grep -q '"jest"' package.json; then
    if output=$(npx jest --verbose 2>&1); then
      log_pass "Tests: $(echo "$output" | grep -E 'Tests:' | tail -1)"
    else
      log_fail "Tests FAILED"
      echo "$output" | tail -30
    fi
  else
    log_warn "No test runner found — skipping tests"
  fi
}

# ============================================================
# Python
# ============================================================

verify_python() {
  log_info "Running Python verification chain..."
  echo ""

  # Type check
  log_info "Step 1/3: Type check (mypy)"
  if command -v mypy &>/dev/null; then
    if output=$(mypy . 2>&1); then
      log_pass "Type check: clean"
    else
      log_fail "Type check FAILED"
      echo "$output" | head -20
    fi
  else
    log_warn "mypy not found — skipping type check"
  fi

  # Lint
  log_info "Step 2/3: Lint (ruff)"
  if command -v ruff &>/dev/null; then
    if output=$(ruff check . 2>&1); then
      log_pass "Lint: clean"
    else
      log_fail "Lint FAILED"
      echo "$output" | head -20
    fi
  elif command -v flake8 &>/dev/null; then
    if output=$(flake8 . 2>&1); then
      log_pass "Lint: clean"
    else
      log_fail "Lint FAILED"
      echo "$output" | head -20
    fi
  else
    log_warn "No linter found — skipping lint"
  fi

  # Tests
  log_info "Step 3/3: Tests (pytest)"
  if command -v pytest &>/dev/null; then
    if output=$(pytest -v --tb=short 2>&1); then
      passed=$(echo "$output" | grep -E "passed" | tail -1)
      log_pass "Tests: $passed"
    else
      log_fail "Tests FAILED"
      echo "$output" | tail -30
    fi
  else
    log_warn "pytest not found — skipping tests"
  fi
}

# ============================================================
# Rust
# ============================================================

verify_rust() {
  log_info "Running Rust verification chain..."
  echo ""

  log_info "Step 1/3: Type check (cargo check)"
  if output=$(cargo check 2>&1); then
    log_pass "Type check: clean"
  else
    log_fail "Type check FAILED"
    echo "$output" | head -20
  fi

  log_info "Step 2/3: Lint (cargo clippy)"
  if output=$(cargo clippy -- -D warnings 2>&1); then
    log_pass "Lint: clean"
  else
    log_fail "Lint FAILED"
    echo "$output" | head -20
  fi

  log_info "Step 3/3: Tests (cargo test)"
  if output=$(cargo test 2>&1); then
    passed=$(echo "$output" | grep -E "test result" | tail -1)
    log_pass "Tests: $passed"
  else
    log_fail "Tests FAILED"
    echo "$output" | tail -30
  fi
}

# ============================================================
# Go
# ============================================================

verify_go() {
  log_info "Running Go verification chain..."
  echo ""

  log_info "Step 1/3: Vet (go vet)"
  if output=$(go vet ./... 2>&1); then
    log_pass "Vet: clean"
  else
    log_fail "Vet FAILED"
    echo "$output" | head -20
  fi

  log_info "Step 2/3: Lint (staticcheck)"
  if command -v staticcheck &>/dev/null; then
    if output=$(staticcheck ./... 2>&1); then
      log_pass "Lint: clean"
    else
      log_fail "Lint FAILED"
      echo "$output" | head -20
    fi
  else
    log_warn "staticcheck not found — skipping (install: go install honnef.co/go/tools/cmd/staticcheck@latest)"
  fi

  log_info "Step 3/3: Tests (go test)"
  if output=$(go test ./... -v 2>&1); then
    passed=$(echo "$output" | grep -c "^--- PASS")
    failed=$(echo "$output" | grep -c "^--- FAIL")
    if [ "$failed" -eq 0 ]; then
      log_pass "Tests: $passed passed, $failed failed"
    else
      log_fail "Tests FAILED: $failed failures"
      echo "$output" | grep "^--- FAIL" | head -10
    fi
  else
    log_fail "Tests FAILED"
    echo "$output" | tail -20
  fi
}

# ============================================================
# Kotlin (Gradle / Android / Maven)
# ============================================================

# Gradle wrapper preferred over a system Gradle; Android projects run the
# unit-test task, JVM/Multiplatform projects run `test`. detekt / ktlint
# run only when declared in the build file (or standalone ktlint installed).
verify_kotlin() {
  log_info "Running Kotlin verification chain..."
  echo ""

  if [ -x "./gradlew" ]; then
    GRADLE="./gradlew"
  elif command -v gradle &>/dev/null; then
    GRADLE="gradle"
  else
    GRADLE=""
  fi

  log_info "Step 1/2: Lint (detekt / ktlint, only when declared)"
  if [ -n "$GRADLE" ] && grep -q "detekt" build.gradle build.gradle.kts 2>/dev/null; then
    if output=$($GRADLE detekt 2>&1); then
      log_pass "Lint: detekt clean"
    else
      log_fail "Lint FAILED (detekt)"
      echo "$output" | head -20
    fi
  elif [ -n "$GRADLE" ] && grep -q "ktlint" build.gradle build.gradle.kts 2>/dev/null; then
    if output=$($GRADLE ktlintCheck 2>&1); then
      log_pass "Lint: ktlintCheck clean"
    else
      log_fail "Lint FAILED (ktlintCheck)"
      echo "$output" | head -20
    fi
  elif command -v ktlint &>/dev/null; then
    if output=$(ktlint 2>&1); then
      log_pass "Lint: ktlint clean"
    else
      log_fail "Lint FAILED (ktlint)"
      echo "$output" | head -20
    fi
  else
    log_warn "No detekt/ktlint declared or installed — skipping lint"
  fi

  log_info "Step 2/2: Tests"
  if [ -n "$GRADLE" ]; then
    if grep -q "com.android" build.gradle build.gradle.kts 2>/dev/null || [ -f "AndroidManifest.xml" ] || [ -f "src/main/AndroidManifest.xml" ]; then
      if output=$($GRADLE testDebugUnitTest 2>&1); then
        log_pass "Tests: testDebugUnitTest passed"
      else
        log_fail "Tests FAILED (testDebugUnitTest)"
        echo "$output" | tail -30
      fi
    elif output=$($GRADLE test 2>&1); then
      log_pass "Tests: gradle test passed"
    else
      log_fail "Tests FAILED (gradle test)"
      echo "$output" | tail -30
    fi
  elif [ -f "pom.xml" ]; then
    if [ -x "./mvnw" ]; then
      MVN="./mvnw"
    else
      MVN="mvn"
    fi
    if output=$($MVN test 2>&1); then
      log_pass "Tests: mvn test passed"
    else
      log_fail "Tests FAILED (mvn test)"
      echo "$output" | tail -30
    fi
  else
    log_fail "No Gradle wrapper/system Gradle or Maven wrapper found — cannot verify Kotlin project"
  fi
}

# ============================================================
# Swift (SwiftPM & Xcode)
# ============================================================

# Discovers an Xcode scheme via `xcodebuild -list -json`, preferring a
# test-sounding scheme; scheme names are never guessed. Prints the scheme
# or nothing.
discover_xcode_scheme() {
  if ! command -v xcodebuild &>/dev/null; then
    return 0
  fi
  if ! command -v python3 &>/dev/null; then
    return 0
  fi
  xcodebuild -list -json 2>/dev/null | python3 -c '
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
' 2>/dev/null || true
}

verify_swift() {
  log_info "Running Swift verification chain..."
  echo ""

  log_info "Step 1/3: Lint (swiftlint, only when configured)"
  if [ -f ".swiftlint.yml" ] && command -v swiftlint &>/dev/null; then
    if output=$(swiftlint lint --strict 2>&1); then
      log_pass "Lint: swiftlint clean"
    else
      log_fail "Lint FAILED (swiftlint)"
      echo "$output" | head -20
    fi
  else
    log_warn "No .swiftlint.yml / swiftlint found — skipping lint"
  fi

  if [ -f "Package.swift" ]; then
    log_info "Step 2/3: Build (swift build)"
    if ! command -v swift &>/dev/null; then
      log_fail "swift toolchain not found — cannot verify SwiftPM project"
      return
    fi
    if output=$(swift build 2>&1); then
      log_pass "Build: clean"
    else
      log_fail "Build FAILED (swift build)"
      echo "$output" | head -20
    fi

    log_info "Step 3/3: Tests (swift test)"
    if output=$(swift test 2>&1); then
      log_pass "Tests: swift test passed"
    else
      log_fail "Tests FAILED (swift test)"
      echo "$output" | tail -30
    fi
  elif compgen -G "*.xcodeproj" >/dev/null || compgen -G "*.xcworkspace" >/dev/null; then
    log_info "Step 2/3: Tests (xcodebuild, discovered scheme)"
    SCHEME=$(discover_xcode_scheme)
    if [ -z "$SCHEME" ]; then
      log_fail "No xcodebuild toolchain or no discoverable scheme — cannot verify Xcode project (no pass claimed)"
      return
    fi
    log_info "Discovered scheme: $SCHEME"
    if output=$(xcodebuild test -scheme "$SCHEME" 2>&1); then
      log_pass "Tests: xcodebuild test -scheme $SCHEME passed"
    else
      log_fail "Tests FAILED (xcodebuild test -scheme $SCHEME)"
      echo "$output" | tail -30
    fi
  else
    log_fail "No Package.swift or Xcode project found — cannot verify Swift project"
  fi
}

# ============================================================
# Dart & Flutter
# ============================================================

# Shared Dart/Flutter chain: `<tool> analyze`, then `<tool> test` -- but
# the test step is skipped cleanly with a warning when no *_test.dart
# exists under test/.
verify_dart_like() {
  local tool="$1"   # dart | flutter
  local label="$2"  # Dart | Flutter

  log_info "Running $label verification chain..."
  echo ""

  if ! command -v "$tool" &>/dev/null; then
    log_fail "$tool toolchain not found — cannot verify $label project"
    return
  fi

  log_info "Step 1/2: Analyze ($tool analyze)"
  if output=$($tool analyze 2>&1); then
    log_pass "Analyze: clean"
  else
    log_fail "Analyze FAILED ($tool analyze)"
    echo "$output" | head -20
  fi

  log_info "Step 2/2: Tests ($tool test)"
  if find test -name "*_test.dart" -print -quit 2>/dev/null | grep -q .; then
    if output=$($tool test 2>&1); then
      log_pass "Tests: $tool test passed"
    else
      log_fail "Tests FAILED ($tool test)"
      echo "$output" | tail -30
    fi
  else
    log_warn "No *_test.dart under test/ — skipping test step"
  fi
}

verify_dart() {
  verify_dart_like dart Dart
}

verify_flutter() {
  verify_dart_like flutter Flutter
}

# ============================================================
# Run detection
# ============================================================

case "$LANG" in
  typescript|ts) verify_typescript ;;
  python|py) verify_python ;;
  rust|rs) verify_rust ;;
  go) verify_go ;;
  kotlin|kt) verify_kotlin ;;
  swift) verify_swift ;;
  dart) verify_dart ;;
  flutter) verify_flutter ;;
  *)
    log_warn "Language '$LANG' not auto-detected or supported yet."
    log_info "Supported: typescript, python, rust, go, kotlin, swift, dart, flutter"
    log_info "Usage: bash verify.sh typescript"
    echo ""
    echo "VERDICT: UNKNOWN — language not identified"
    exit 1
    ;;
esac

# ============================================================
# Final Verdict
# ============================================================

echo ""
echo "════════════════════════════════════════════════"
echo ""
echo "Results: ${GREEN}${PASS} passed${NC}, ${RED}${FAIL} failed${NC}"
echo ""

if [ "$FAIL" -eq 0 ]; then
  echo -e "${GREEN}VERDICT: PASS${NC}"
  echo ""
  exit 0
else
  echo -e "${RED}VERDICT: FAIL${NC}"
  echo ""
  echo "Failed checks:"
  printf "%b\n" "$FAILURES"
  echo ""
  exit 1
fi
