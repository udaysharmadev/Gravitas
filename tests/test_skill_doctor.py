"""The portable skill doctor must distinguish imported from enabled plugins."""
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).parents[1]
DOCTOR_PATH = ROOT / "skills" / "gravitas" / "scripts" / "doctor.py"
SPEC = importlib.util.spec_from_file_location("gravitas_skill_doctor", DOCTOR_PATH)
doctor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(doctor)


class SkillDoctorTests(unittest.TestCase):
    def test_imported_but_disabled_native_plugin_reports_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            native = home / ".gemini/config/plugins/gravitas-native"
            native.mkdir(parents=True)
            (native / "plugin.json").write_text(json.dumps({"name": "gravitas"}), encoding="utf-8")
            (native / "hooks.json").write_text("{}", encoding="utf-8")
            manifest = home / ".gemini/config/import_manifest.json"
            manifest.parent.mkdir(parents=True, exist_ok=True)
            manifest.write_text(json.dumps({"imports": [{"name": "gravitas-native"}]}), encoding="utf-8")
            inventory = [{"name": "gravitas", "enabled": False, "path": str(native)}]
            completed = subprocess.CompletedProcess(["agy"], 0, stdout=json.dumps(inventory), stderr="")
            with patch.object(doctor.Path, "home", return_value=home), \
                    patch.object(doctor.shutil, "which", return_value="/fake/agy"), \
                    patch.object(doctor.subprocess, "run", return_value=completed), \
                    redirect_stdout(io.StringIO()) as out:
                self.assertEqual(doctor.main(), 0)
        result = json.loads(out.getvalue())
        self.assertTrue(result["gravitas_native_detected"])
        self.assertEqual(result["native_plugin_state"], "disabled")
        self.assertFalse(result["native_plugin_enabled"])
        self.assertTrue(result["native_hooks_available"])
        self.assertIn("agy plugin enable gravitas`", result["native_plugin_action"])

    def test_missing_cli_or_invalid_inventory_stays_unknown(self):
        with patch.object(doctor.shutil, "which", return_value=None):
            self.assertEqual(doctor.native_plugin_state({"gravitas-native"}),
                             {"status": "unavailable", "enabled": None, "name": None})
        completed = subprocess.CompletedProcess(["agy"], 1, stdout="not-json", stderr="failed")
        with patch.object(doctor.shutil, "which", return_value="/fake/agy"), \
                patch.object(doctor.subprocess, "run", return_value=completed):
            self.assertEqual(doctor.native_plugin_state({"gravitas-native"}),
                             {"status": "unavailable", "enabled": None, "name": None})


if __name__ == "__main__":
    unittest.main()
