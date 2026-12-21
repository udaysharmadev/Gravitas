"""Runtime dependency selection for Antigravity hook processes."""
import sys
import tempfile
import types
import unittest
from importlib.machinery import ModuleSpec
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import hook_runtime


class HookRuntimeTests(unittest.TestCase):
    def test_skips_eager_jsonschema_import_when_module_spec_exists(self):
        fake_spec = ModuleSpec(name="jsonschema", loader=None, origin="/tmp/jsonschema/__init__.py")
        with patch.dict(hook_runtime.sys.modules, {}, clear=False), \
                patch.object(hook_runtime.importlib.util, "find_spec", return_value=fake_spec), \
                patch.object(hook_runtime.subprocess, "run") as run:
            hook_runtime.sys.modules.pop("jsonschema", None)
            hook_runtime.ensure_jsonschema_runtime()
            self.assertNotIn("jsonschema", hook_runtime.sys.modules)
            run.assert_not_called()

    def test_ignores_namespace_only_jsonschema_directory(self):
        namespace_spec = ModuleSpec(name="jsonschema", loader=None, origin=None)
        alternate = str(Path(sys.executable).with_name("python-with-jsonschema.exe"))
        with patch.dict(hook_runtime.sys.modules, {"jsonschema": types.ModuleType("jsonschema")}), \
                patch.object(hook_runtime.importlib.util, "find_spec", return_value=namespace_spec):
            # Already-loaded module short-circuits immediately.
            hook_runtime.ensure_jsonschema_runtime()

        with patch.dict(hook_runtime.sys.modules, {}, clear=False), \
                patch.object(hook_runtime.importlib.util, "find_spec", return_value=namespace_spec), \
                patch.object(hook_runtime.shutil, "which", return_value=alternate), \
                patch.object(hook_runtime.sys, "argv", [str(ROOT / "hook.py")]):
            hook_runtime.sys.modules.pop("jsonschema", None)
            if hook_runtime.os.name == "nt":
                with patch.object(hook_runtime.subprocess, "run", side_effect=[
                        type("Probe", (), {"returncode": 0})(), RuntimeError("reexec")]) as run:
                    with self.assertRaises(RuntimeError):
                        hook_runtime.ensure_jsonschema_runtime()
                args = run.call_args.args[0]
            else:
                with patch.object(hook_runtime.subprocess, "run", return_value=type("Probe", (), {"returncode": 0})()), \
                        patch.object(hook_runtime.os, "execvpe", side_effect=RuntimeError("reexec")) as execvpe:
                    with self.assertRaises(RuntimeError):
                        hook_runtime.ensure_jsonschema_runtime()
                args = execvpe.call_args.args[1]
            self.assertEqual(args[0], alternate)

    def test_reexecs_hook_with_python_that_has_jsonschema(self):
        class ReexecRequested(Exception):
            pass

        alternate = str(Path(sys.executable).with_name("python-with-jsonschema.exe"))
        with patch.dict(hook_runtime.sys.modules, {}, clear=False), \
                patch.object(hook_runtime.importlib.util, "find_spec", return_value=None), \
                patch.object(hook_runtime.shutil, "which", return_value=alternate), \
                patch.object(hook_runtime.sys, "argv", [str(ROOT / "hook.py"), "--sample"]):
            hook_runtime.sys.modules.pop("jsonschema", None)
            if hook_runtime.os.name == "nt":
                with patch.object(hook_runtime.subprocess, "run", side_effect=[
                        type("Probe", (), {"returncode": 0})(), ReexecRequested()]) as run:
                    with self.assertRaises(ReexecRequested):
                        hook_runtime.ensure_jsonschema_runtime()
                args = run.call_args.args[0]
            else:
                with patch.object(hook_runtime.subprocess, "run", return_value=type("Probe", (), {"returncode": 0})()), \
                        patch.object(hook_runtime.os, "execvpe", side_effect=ReexecRequested) as execvpe:
                    with self.assertRaises(ReexecRequested):
                        hook_runtime.ensure_jsonschema_runtime()
                args = execvpe.call_args.args[1]
            self.assertEqual(args[0], alternate)
            self.assertTrue(args[1].endswith("hook.py"))
            self.assertEqual(args[2], "--sample")

    def test_prefers_virtual_env_python_when_set(self):
        class ReexecRequested(Exception):
            pass

        with tempfile.TemporaryDirectory() as directory:
            venv = Path(directory) / ".venv"
            venv_python = venv / ("Scripts/python.exe" if hook_runtime.os.name == "nt" else "bin/python")
            venv_python.parent.mkdir(parents=True)
            venv_python.write_text("", encoding="utf-8")

            with patch.dict(hook_runtime.os.environ, {"VIRTUAL_ENV": str(venv)}), \
                    patch.dict(hook_runtime.sys.modules, {}, clear=False), \
                    patch.object(hook_runtime.importlib.util, "find_spec", return_value=None), \
                    patch.object(hook_runtime.shutil, "which", return_value=None), \
                    patch.object(hook_runtime.sys, "argv", [str(ROOT / "hook.py")]):
                hook_runtime.sys.modules.pop("jsonschema", None)
                if hook_runtime.os.name == "nt":
                    with patch.object(hook_runtime.subprocess, "run", side_effect=[
                            type("Probe", (), {"returncode": 0})(), ReexecRequested()]) as run:
                        with self.assertRaises(ReexecRequested):
                            hook_runtime.ensure_jsonschema_runtime()
                    args = run.call_args.args[0]
                else:
                    with patch.object(hook_runtime.subprocess, "run", return_value=type("Probe", (), {"returncode": 0})()), \
                            patch.object(hook_runtime.os, "execvpe", side_effect=ReexecRequested) as execvpe:
                        with self.assertRaises(ReexecRequested):
                            hook_runtime.ensure_jsonschema_runtime()
                    args = execvpe.call_args.args[1]
                self.assertEqual(Path(args[0]).resolve(), venv_python.resolve())

    def test_discovers_uv_tool_python_when_path_lacks_jsonschema(self):
        class ReexecRequested(Exception):
            pass

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            rel_py = Path("Scripts/python.exe") if hook_runtime.os.name == "nt" else Path("bin/python")
            uv_python = home / ".local" / "share" / "uv" / "tools" / "gravitas-agent-runtime" / rel_py
            uv_python.parent.mkdir(parents=True)
            uv_python.write_text("", encoding="utf-8")

            with patch.dict(hook_runtime.os.environ, {}, clear=False), \
                    patch.dict(hook_runtime.sys.modules, {}, clear=False), \
                    patch.object(hook_runtime.Path, "home", return_value=home), \
                    patch.object(hook_runtime.importlib.util, "find_spec", return_value=None), \
                    patch.object(hook_runtime.shutil, "which", return_value=None), \
                    patch.object(hook_runtime.sys, "argv", [str(ROOT / "hook.py")]):
                hook_runtime.os.environ.pop("VIRTUAL_ENV", None)
                hook_runtime.sys.modules.pop("jsonschema", None)
                if hook_runtime.os.name == "nt":
                    with patch.object(hook_runtime.subprocess, "run", side_effect=[
                            type("Probe", (), {"returncode": 0})(), ReexecRequested()]) as run:
                        with self.assertRaises(ReexecRequested):
                            hook_runtime.ensure_jsonschema_runtime()
                    args = run.call_args.args[0]
                else:
                    with patch.object(hook_runtime.subprocess, "run", return_value=type("Probe", (), {"returncode": 0})()), \
                            patch.object(hook_runtime.os, "execvpe", side_effect=ReexecRequested) as execvpe:
                        with self.assertRaises(ReexecRequested):
                            hook_runtime.ensure_jsonschema_runtime()
                    args = execvpe.call_args.args[1]
                self.assertEqual(Path(args[0]).resolve(), uv_python.resolve())
