"""Runtime dependency selection for Antigravity hook processes."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import hook_runtime


class HookRuntimeTests(unittest.TestCase):
    def test_reexecs_hook_with_python_that_has_jsonschema(self):
        class ReexecRequested(Exception):
            pass

        alternate = str(Path(sys.executable).with_name("python-with-jsonschema.exe"))
        with patch.object(hook_runtime.importlib, "import_module", side_effect=ImportError), \
                patch.object(hook_runtime.shutil, "which", return_value=alternate), \
                patch.object(hook_runtime.sys, "argv", [str(ROOT / "hook.py"), "--sample"]):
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
