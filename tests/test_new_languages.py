"""Tests for Kotlin, Swift, and Dart/Flutter language support.

Covers project detection (detect_project.py), the verification runner
(verify.py), validator discovery with provenance (gravitas_verify.py),
and bash smoke tests (verify.sh, run-checks.sh) against temp fixture
projects with mocked PATH binaries -- the dev container has no live
Swift/Dart/Flutter/Gradle/Xcode toolchain, so the new chains are
exercised with mocks plus fixtures, never with a real toolchain.
"""
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import gravitas_verify  # noqa: E402
from gravitas_verify import discover_validators  # noqa: E402


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


detect = load_module(
    "skill_detect_project", ROOT / "skills" / "gravitas" / "scripts" / "detect_project.py")
verify = load_module(
    "skill_verify", ROOT / "skills" / "gravitas" / "scripts" / "verify.py")

VERIFY_SH = ROOT / "skills" / "gravitas" / "scripts" / "verify.sh"
RUN_CHECKS_SH = ROOT / "skills" / "gravitas" / "scripts" / "run-checks.sh"

# A mock binary: logs its argv to $MOCK_LOG and exits 0.
MOCK_BIN = '#!/bin/sh\necho "$0 $@" >> "$MOCK_LOG"\nexit 0\n'

XCODEBUILD_MOCK = """#!/bin/sh
if [ "$1" = "-list" ]; then
  echo '{"project": {"schemes": ["App", "AppTests"]}}'
  exit 0
fi
echo "$@" >> "$MOCK_LOG"
exit 0
"""

FLUTTER_PUBSPEC = """name: demo
description: A Flutter app.
environment:
  sdk: ">=3.0.0 <4.0.0"
dependencies:
  flutter:
    sdk: flutter
"""

DART_PUBSPEC = """name: demo
description: A pure Dart package.
environment:
  sdk: ">=3.0.0 <4.0.0"
dependencies:
  args: ^2.4.0
"""


def make_bin(bin_dir: Path, name: str, content: str = MOCK_BIN) -> None:
    path = bin_dir / name
    path.write_text(content)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


class NewLanguagesTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "mock.log"
        self.old_path = os.environ.get("PATH", "")
        self.old_cwd = os.getcwd()
        os.environ["PATH"] = str(self.bin) + os.pathsep + self.old_path
        os.environ["MOCK_LOG"] = str(self.log)

    def tearDown(self):
        os.environ["PATH"] = self.old_path
        os.environ.pop("MOCK_LOG", None)
        os.chdir(self.old_cwd)
        self.temp.cleanup()

    def fixture(self, name="proj"):
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def write(self, root: Path, rel: str, content: str = "") -> Path:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def run_bash(self, script: Path, cwd: Path, *args) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["PATH"] = str(self.bin) + os.pathsep + self.old_path
        env["MOCK_LOG"] = str(self.log)
        bash = shutil.which("bash")
        if os.name == "nt":
            git = shutil.which("git")
            if git:
                git_bash = Path(git).resolve().parents[1] / "bin" / "bash.exe"
                if git_bash.is_file():
                    bash = str(git_bash)
        if not bash:
            self.skipTest("Bash is unavailable")
        return subprocess.run(
            [bash, str(script), *[str(a) for a in args]],
            cwd=cwd, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )


class DetectionTests(NewLanguagesTestCase):
    def test_kotlin_detected_via_build_gradle_kts(self):
        proj = self.fixture()
        self.write(proj, "build.gradle.kts", 'plugins { kotlin("jvm") }\n')
        self.write(proj, "src/main/kotlin/App.kt", "fun main() {}\n")
        self.assertEqual(detect.detect_language(proj), "kotlin")

    def test_kotlin_detected_via_build_gradle_with_kt_sources(self):
        proj = self.fixture()
        self.write(proj, "build.gradle", "plugins { id 'java' }\n")
        self.write(proj, "src/main/kotlin/App.kt", "fun main() {}\n")
        self.assertEqual(detect.detect_language(proj), "kotlin")

    def test_java_still_detected_via_build_gradle_without_kt(self):
        proj = self.fixture()
        self.write(proj, "build.gradle", "plugins { id 'java' }\n")
        self.write(proj, "src/main/java/App.java", "class App {}\n")
        self.assertEqual(detect.detect_language(proj), "java")

    def test_kotlin_detected_via_pom_with_kt_sources(self):
        proj = self.fixture()
        self.write(proj, "pom.xml", "<project/>\n")
        self.write(proj, "src/main/kotlin/App.kt", "fun main() {}\n")
        self.assertEqual(detect.detect_language(proj), "kotlin")

    def test_swift_detected_via_package_swift(self):
        proj = self.fixture()
        self.write(proj, "Package.swift", "// swift-tools-version:5.9\n")
        self.write(proj, "Sources/App/main.swift", 'print("hi")\n')
        self.assertEqual(detect.detect_language(proj), "swift")

    def test_swift_detected_via_xcodeproj(self):
        proj = self.fixture()
        (proj / "App.xcodeproj").mkdir()
        self.write(proj, "App.xcodeproj/project.pbxproj", "")
        self.write(proj, "App/App.swift", 'print("hi")\n')
        self.assertEqual(detect.detect_language(proj), "swift")

    def test_swift_detected_via_xcworkspace(self):
        proj = self.fixture()
        (proj / "App.xcworkspace").mkdir()
        self.write(proj, "App/App.swift", 'print("hi")\n')
        self.assertEqual(detect.detect_language(proj), "swift")

    def test_flutter_detected_via_pubspec(self):
        proj = self.fixture()
        self.write(proj, "pubspec.yaml", FLUTTER_PUBSPEC)
        self.write(proj, "lib/main.dart", "void main() {}\n")
        self.assertEqual(detect.detect_language(proj), "flutter")

    def test_dart_detected_via_pubspec(self):
        proj = self.fixture()
        self.write(proj, "pubspec.yaml", DART_PUBSPEC)
        self.write(proj, "lib/main.dart", "void main() {}\n")
        self.assertEqual(detect.detect_language(proj), "dart")

    def test_csharp_csproj_glob_now_matches(self):
        # Regression: ".csproj" was a literal filename and never matched.
        proj = self.fixture()
        self.write(proj, "App.csproj", "<Project/>\n")
        self.assertEqual(detect.detect_language(proj), "csharp")

    def test_csharp_sln_glob_now_matches(self):
        proj = self.fixture()
        self.write(proj, "App.sln", "Microsoft Visual Studio Solution File\n")
        self.assertEqual(detect.detect_language(proj), "csharp")

    def test_count_source_files_kotlin_excludes_build_dirs(self):
        proj = self.fixture()
        self.write(proj, "build.gradle.kts", 'plugins { kotlin("jvm") }\n')
        self.write(proj, "src/main/kotlin/App.kt", "fun main() {}\n")
        self.write(proj, "build/App.kt", "fun fake() {}\n")
        self.write(proj, ".gradle/Fake.kt", "fun fake() {}\n")
        self.assertEqual(detect.count_source_files(proj, "kotlin"), 2)

    def test_kotlin_detection_and_count_ignore_excluded_ancestor_dirs(self):
        proj = self.fixture("build/kotlin-app")
        self.write(proj, "build.gradle", "plugins { id 'java' }\n")
        self.write(proj, "src/main/kotlin/App.kt", "fun main() {}\n")
        self.write(proj, "src/test/kotlin/AppTest.kt", "fun testApp() {}\n")
        self.write(proj, "build/Generated.kt", "fun generated() {}\n")
        self.assertEqual(detect.detect_language(proj), "kotlin")
        self.assertEqual(detect.count_source_files(proj, "kotlin"), 2)
        self.assertTrue(verify._has_kotlin_sources(proj))
        only_build = self.fixture("build/java-app")
        self.write(only_build, "build.gradle", "plugins { id 'java' }\n")
        self.write(only_build, "build/Generated.kt", "fun generated() {}\n")
        self.assertFalse(verify._has_kotlin_sources(only_build))

    def test_has_tests_ignores_excluded_directories(self):
        proj = self.fixture()
        self.write(proj, "package.json", "{}\n")
        self.write(proj, "node_modules/dep/index.test.ts", "test('dep', () => {})\n")
        self.assertFalse(detect.has_tests(proj, "typescript"))
        self.write(proj, "src/app.test.ts", "test('app', () => {})\n")
        self.assertTrue(detect.has_tests(proj, "typescript"))

    def test_detect_language_ignores_glob_markers_in_excluded_directories(self):
        csproj_proj = self.fixture("excluded-csproj")
        self.write(csproj_proj, "node_modules/dep/foo.csproj", "<Project/>\n")
        self.assertEqual(detect.detect_language(csproj_proj), "unknown")

        xcode_proj = self.fixture("excluded-xcode")
        self.write(xcode_proj, "build/App.xcodeproj/project.pbxproj", "")
        self.assertEqual(detect.detect_language(xcode_proj), "unknown")

        pods_proj = self.fixture("excluded-pods")
        self.write(pods_proj, "Pods/Lib.xcworkspace/contents.xcworkspacedata", "")
        self.assertEqual(detect.detect_language(pods_proj), "unknown")

    def test_detect_language_allows_glob_markers_under_excluded_ancestor_dir(self):
        proj = self.fixture("node_modules/my-pkg")
        self.write(proj, "App.csproj", "<Project/>\n")
        self.assertEqual(detect.detect_language(proj), "csharp")


class VerifyRunnerTests(NewLanguagesTestCase):
    def test_verify_detects_kotlin_before_java(self):
        proj = self.fixture()
        self.write(proj, "build.gradle.kts", 'plugins { kotlin("jvm") }\n')
        os.chdir(proj)
        self.assertEqual(verify.detect_language(), "kotlin")

    def test_verify_detects_swift(self):
        proj = self.fixture()
        self.write(proj, "Package.swift", "// swift-tools-version:5.9\n")
        os.chdir(proj)
        self.assertEqual(verify.detect_language(), "swift")

    def test_verify_detects_flutter_and_dart(self):
        flutter_proj = self.fixture("flutter-proj")
        self.write(flutter_proj, "pubspec.yaml", FLUTTER_PUBSPEC)
        os.chdir(flutter_proj)
        self.assertEqual(verify.detect_language(), "flutter")
        dart_proj = self.fixture("dart-proj")
        self.write(dart_proj, "pubspec.yaml", DART_PUBSPEC)
        os.chdir(dart_proj)
        self.assertEqual(verify.detect_language(), "dart")

    def test_fallback_kotlin_gradle_jvm(self):
        proj = self.fixture()
        self.write(proj, "build.gradle.kts", 'plugins { kotlin("jvm") }\n')
        gradlew = self.write(proj, "gradlew", "#!/bin/sh\nexit 0\n")
        gradlew.chmod(gradlew.stat().st_mode | stat.S_IEXEC)
        self.assertEqual(verify.fallback_command("kotlin", proj), "./gradlew test")

    def test_fallback_kotlin_android_test_debug_unit_test(self):
        proj = self.fixture()
        self.write(proj, "build.gradle.kts",
                   'plugins { id("com.android.application") }\n')
        gradlew = self.write(proj, "gradlew", "#!/bin/sh\nexit 0\n")
        gradlew.chmod(gradlew.stat().st_mode | stat.S_IEXEC)
        self.assertEqual(verify.fallback_command("kotlin", proj),
                         "./gradlew testDebugUnitTest")

    def test_fallback_kotlin_maven(self):
        proj = self.fixture()
        self.write(proj, "pom.xml", "<project/>\n")
        mvnw = self.write(proj, "mvnw", "#!/bin/sh\nexit 0\n")
        mvnw.chmod(mvnw.stat().st_mode | stat.S_IEXEC)
        self.assertEqual(verify.fallback_command("kotlin", proj), "./mvnw test")

    def test_fallback_swift_swiftpm(self):
        proj = self.fixture()
        self.write(proj, "Package.swift", "// swift-tools-version:5.9\n")
        self.assertEqual(verify.fallback_command("swift", proj),
                         "swift build && swift test")

    def test_fallback_swift_xcode_discovers_test_scheme(self):
        proj = self.fixture()
        (proj / "App.xcodeproj").mkdir()
        listing = subprocess.CompletedProcess(
            ["xcodebuild", "-list", "-json"], 0,
            stdout='{"project": {"schemes": ["App", "AppTests"]}}', stderr="")
        with patch.object(verify.shutil, "which", return_value="xcodebuild"), \
             patch.object(verify.subprocess, "run", return_value=listing):
            self.assertEqual(verify.fallback_command("swift", proj),
                             ["xcodebuild", "test", "-scheme", "AppTests"])

    def test_xcode_fallback_preserves_scheme_as_one_argv_value(self):
        proj = self.fixture()
        (proj / "App.xcodeproj").mkdir()
        scheme = "Unit Tests && command_that_must_not_run"
        mock = (
            "#!/bin/sh\n"
            "if [ \"$1\" = \"-list\" ]; then\n"
            f"  printf '%s\\n' '{json.dumps({'project': {'schemes': [scheme]}})}'\n"
            "  exit 0\n"
            "fi\n"
            "printf '[%s]\\n' \"$@\" >> \"$MOCK_LOG\"\n"
            "exit 0\n"
        )
        listing = subprocess.CompletedProcess(
            ["xcodebuild", "-list", "-json"], 0,
            stdout=json.dumps({"project": {"schemes": [scheme]}}), stderr="")
        execution = subprocess.CompletedProcess(
            ["xcodebuild", "test", "-scheme", scheme], 0, stdout="", stderr="")
        with patch.object(verify.shutil, "which", return_value="xcodebuild"), \
             patch.object(verify.subprocess, "run", side_effect=[listing, execution]) as run:
            command = verify.fallback_command("swift", proj)
            success, output = verify.run_verification(command)

        self.assertTrue(success, output)
        self.assertEqual(run.call_args_list[1].args[0],
                         ["xcodebuild", "test", "-scheme", scheme])

    def test_discovered_xcode_scheme_reaches_runner_as_argv(self):
        proj = self.fixture()
        (proj / "App.xcodeproj").mkdir()
        scheme = "Unit Tests && command_that_must_not_run"
        mock = (
            "#!/bin/sh\n"
            "if [ \"$1\" = \"-list\" ]; then\n"
            f"  printf '%s\\n' '{json.dumps({'project': {'schemes': [scheme]}})}'\n"
            "  exit 0\n"
            "fi\n"
            "printf '[%s]\\n' \"$@\" >> \"$MOCK_LOG\"\n"
            "exit 0\n"
        )
        listing = subprocess.CompletedProcess(
            ["xcodebuild", "-list", "-json"], 0,
            stdout=json.dumps({"project": {"schemes": [scheme]}}), stderr="")
        execution = subprocess.CompletedProcess(
            ["xcodebuild", "test", "-scheme", scheme], 0, stdout="", stderr="")
        os.chdir(proj)
        old_argv = sys.argv
        sys.argv = ["verify.py"]
        try:
            with patch.object(verify.shutil, "which", return_value="xcodebuild"), \
                 patch.object(verify.subprocess, "run", side_effect=[listing, execution]) as run:
                with self.assertRaises(SystemExit) as exit_call:
                    verify.main()
        finally:
            sys.argv = old_argv

        self.assertEqual(exit_call.exception.code, 0)
        self.assertEqual(run.call_args_list[1].args[0],
                         ["xcodebuild", "test", "-scheme", scheme])

    def test_fallback_swift_xcode_without_toolchain_returns_none(self):
        proj = self.fixture()
        (proj / "App.xcodeproj").mkdir()
        os.environ["PATH"] = str(self.bin)  # no xcodebuild anywhere
        self.assertIsNone(verify.fallback_command("swift", proj))

    def test_fallback_dart_flutter_analyze_only_without_tests(self):
        flutter_proj = self.fixture("flutter-proj")
        self.write(flutter_proj, "pubspec.yaml", FLUTTER_PUBSPEC)
        self.assertEqual(verify.fallback_command("flutter", flutter_proj),
                         "flutter analyze")
        dart_proj = self.fixture("dart-proj")
        self.write(dart_proj, "pubspec.yaml", DART_PUBSPEC)
        self.assertEqual(verify.fallback_command("dart", dart_proj),
                         "dart analyze")
        self.write(flutter_proj, "test/widget_test.dart", "void main() {}\n")
        self.assertEqual(verify.fallback_command("flutter", flutter_proj),
                         "flutter analyze && flutter test")


class DiscoveryTests(NewLanguagesTestCase):
    def test_gradle_test_wrapper_preferred_with_provenance(self):
        proj = self.fixture()
        self.write(proj, "build.gradle.kts", 'plugins { kotlin("jvm") }\n')
        self.write(proj, "gradlew", "#!/bin/sh\nexit 0\n")
        make_bin(self.bin, "gradle")
        catalog = discover_validators(proj)
        entry = next(v for v in catalog["validators"] if v["id"] == "gradle-test")
        self.assertEqual(entry["command"], ["./gradlew", "test"])
        self.assertIn("config:build.gradle.kts", entry["provenance"])
        self.assertIn("binary:./gradlew", entry["provenance"])

    def test_maven_test_discovered(self):
        proj = self.fixture()
        self.write(proj, "pom.xml", "<project/>\n")
        self.write(proj, "mvnw", "#!/bin/sh\nexit 0\n")
        catalog = discover_validators(proj)
        entry = next(v for v in catalog["validators"] if v["id"] == "maven-test")
        self.assertEqual(entry["command"], ["./mvnw", "test"])

    def test_swift_test_discovered(self):
        proj = self.fixture()
        self.write(proj, "Package.swift", "// swift-tools-version:5.9\n")
        with patch.object(gravitas_verify.shutil, "which",
                          side_effect=lambda name: name if name == "swift" else None):
            catalog = discover_validators(proj)
        entry = next(v for v in catalog["validators"] if v["id"] == "swift-test")
        self.assertEqual(entry["command"], ["swift", "test"])
        self.assertIn("config:Package.swift", entry["provenance"])

    def test_swiftlint_only_when_configured(self):
        proj = self.fixture()
        self.write(proj, "Package.swift", "// swift-tools-version:5.9\n")
        def which(name):
            return name if name in {"swift", "swiftlint"} else None
        with patch.object(gravitas_verify.shutil, "which", side_effect=which):
            self.assertNotIn("swiftlint",
                             [v["id"] for v in discover_validators(proj)["validators"]])
            self.write(proj, ".swiftlint.yml", "disabled_rules:\n  - todo\n")
            catalog = discover_validators(proj)
        entry = next(v for v in catalog["validators"] if v["id"] == "swiftlint")
        self.assertEqual(entry["command"], ["swiftlint", "lint", "--strict"])

    def test_flutter_discovery_from_pubspec(self):
        proj = self.fixture()
        self.write(proj, "pubspec.yaml", FLUTTER_PUBSPEC)
        self.write(proj, "test/widget_test.dart", "void main() {}\n")
        with patch.object(gravitas_verify.shutil, "which",
                          side_effect=lambda name: name if name == "flutter" else None):
            ids = [v["id"] for v in discover_validators(proj)["validators"]]
        self.assertIn("flutter-test", ids)
        self.assertIn("flutter-analyze", ids)
        self.assertNotIn("dart-test", ids)
        self.assertNotIn("dart-analyze", ids)

    def test_dart_discovery_from_pubspec(self):
        proj = self.fixture()
        self.write(proj, "pubspec.yaml", DART_PUBSPEC)
        self.write(proj, "test/main_test.dart", "void main() {}\n")
        with patch.object(gravitas_verify.shutil, "which",
                          side_effect=lambda name: name if name == "dart" else None):
            ids = [v["id"] for v in discover_validators(proj)["validators"]]
        self.assertIn("dart-test", ids)
        self.assertIn("dart-analyze", ids)
        self.assertNotIn("flutter-test", ids)

    def test_xcode_scheme_discovery_prefers_test_scheme(self):
        proj = self.fixture()
        (proj / "App.xcodeproj").mkdir()
        listing = subprocess.CompletedProcess(
            ["xcodebuild", "-list", "-json"], 0,
            stdout=json.dumps({"project": {"schemes": ["App", "AppTests"]}}), stderr="")
        with patch.object(gravitas_verify.shutil, "which", return_value="xcodebuild"), \
             patch.object(subprocess, "run", return_value=listing):
            catalog = discover_validators(proj)
        entry = next(v for v in catalog["validators"] if v["id"] == "xcode-test")
        self.assertEqual(entry["command"],
                         ["xcodebuild", "test", "-scheme", "AppTests"])
        self.assertIn("scheme:AppTests", entry["provenance"])

    def test_gradle_detekt_only_when_declared(self):
        proj = self.fixture()
        self.write(proj, "build.gradle.kts", 'plugins { kotlin("jvm") }\n')
        self.write(proj, "gradlew", "#!/bin/sh\nexit 0\n")
        self.assertNotIn("gradle-detekt",
                         [v["id"] for v in discover_validators(proj)["validators"]])
        self.write(proj, "build.gradle.kts",
                   'plugins { kotlin("jvm"); id("io.gitlab.arturbosch.detekt") }\n')
        catalog = discover_validators(proj)
        entry = next(v for v in catalog["validators"] if v["id"] == "gradle-detekt")
        self.assertEqual(entry["command"], ["./gradlew", "detekt"])

    def test_nested_marker_ignores_excluded_ancestor_but_skips_inner_node_modules(self):
        proj = self.fixture("node_modules/my-pkg")
        self.write(proj, "sub/pyproject.toml", "[tool.pytest.ini_options]\n")
        with patch.object(gravitas_verify.shutil, "which",
                          side_effect=lambda name: name if name == "pytest" else None):
            ids = [v["id"] for v in discover_validators(proj)["validators"]]
        self.assertIn("pytest", ids)

        inner_only = self.fixture("clean-pkg")
        self.write(inner_only, "node_modules/dep/pyproject.toml", "[tool.pytest.ini_options]\n")
        with patch.object(gravitas_verify.shutil, "which",
                          side_effect=lambda name: name if name == "pytest" else None):
            ids = [v["id"] for v in discover_validators(inner_only)["validators"]]
        self.assertNotIn("pytest", ids)


class BashSmokeTests(NewLanguagesTestCase):
    def test_verify_sh_kotlin_passes(self):
        proj = self.fixture()
        self.write(proj, "build.gradle.kts", 'plugins { kotlin("jvm") }\n')
        gradlew = self.write(proj, "gradlew", MOCK_BIN)
        gradlew.chmod(gradlew.stat().st_mode | stat.S_IEXEC)
        result = self.run_bash(VERIFY_SH, proj)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("VERDICT: PASS", result.stdout)
        self.assertIn("gradlew test", self.log.read_text())

    def test_verify_sh_swiftpm_passes_and_xcode_fails_honestly_without_toolchain(self):
        spm = self.fixture("spm")
        self.write(spm, "Package.swift", "// swift-tools-version:5.9\n")
        make_bin(self.bin, "swift")
        result = self.run_bash(VERIFY_SH, spm)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("VERDICT: PASS", result.stdout)

        xcode = self.fixture("xcode")
        (xcode / "App.xcodeproj").mkdir()
        result = self.run_bash(VERIFY_SH, xcode)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("VERDICT: FAIL", result.stdout)
        self.assertIn("no discoverable scheme", result.stdout)

    def test_verify_sh_dart_and_flutter_pass(self):
        dart_proj = self.fixture("dart-proj")
        self.write(dart_proj, "pubspec.yaml", DART_PUBSPEC)
        self.write(dart_proj, "test/main_test.dart", "void main() {}\n")
        make_bin(self.bin, "dart")
        result = self.run_bash(VERIFY_SH, dart_proj)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("VERDICT: PASS", result.stdout)

        flutter_proj = self.fixture("flutter-proj")
        self.write(flutter_proj, "pubspec.yaml", FLUTTER_PUBSPEC)
        self.write(flutter_proj, "test/widget_test.dart", "void main() {}\n")
        make_bin(self.bin, "flutter")
        result = self.run_bash(VERIFY_SH, flutter_proj)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("VERDICT: PASS", result.stdout)

    def test_run_checks_sh_new_languages_pass(self):
        kotlin_proj = self.fixture("kotlin-proj")
        self.write(kotlin_proj, "build.gradle.kts", 'plugins { kotlin("jvm") }\n')
        gradlew = self.write(kotlin_proj, "gradlew", MOCK_BIN)
        gradlew.chmod(gradlew.stat().st_mode | stat.S_IEXEC)
        result = self.run_bash(RUN_CHECKS_SH, self.root, kotlin_proj)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        spm = self.fixture("spm")
        self.write(spm, "Package.swift", "// swift-tools-version:5.9\n")
        make_bin(self.bin, "swift")
        result = self.run_bash(RUN_CHECKS_SH, self.root, spm)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        flutter_proj = self.fixture("flutter-proj")
        self.write(flutter_proj, "pubspec.yaml", FLUTTER_PUBSPEC)
        self.write(flutter_proj, "test/widget_test.dart", "void main() {}\n")
        make_bin(self.bin, "flutter")
        result = self.run_bash(RUN_CHECKS_SH, self.root, flutter_proj)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
