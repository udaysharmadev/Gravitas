#!/usr/bin/env python3
"""Report portable GRAVITAS Core and known Native plugin discovery state."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path


def sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def native_plugin_state(plugin_names: set[str]) -> dict:
    """Read enabled state from Antigravity's installed-plugin inventory.

    An import manifest means a plugin was staged; it does not mean hooks are
    enabled in the host. Unknown command or output states stay unknown.
    """
    executable = shutil.which("agy")
    if not executable:
        return {"status": "unavailable", "enabled": None, "name": None}
    try:
        result = subprocess.run([executable, "plugin", "list", "--json"],
                                capture_output=True, text=True, check=False, timeout=5)
        plugins = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired, json.JSONDecodeError):
        plugins = None
    if not isinstance(plugins, list):
        return {"status": "unavailable", "enabled": None, "name": None}
    matches = [item for item in plugins if isinstance(item, dict)
               and item.get("name") in plugin_names]
    if not matches:
        return {"status": "available", "enabled": False, "name": None}
    enabled = [item.get("enabled") for item in matches if type(item.get("enabled")) is bool]
    if not enabled:
        return {"status": "unknown", "enabled": None,
                "name": matches[0].get("name")}
    return {"status": "enabled" if any(enabled) else "disabled",
            "enabled": any(enabled), "name": matches[0].get("name")}


def main() -> int:
    skill_root = Path(__file__).resolve().parents[1]
    home = Path.home()
    native_candidates = [
        home / ".gemini/config/plugins/gravitas-native",
        home / ".gemini/antigravity-cli/plugins/gravitas-native",
        # Pre-bundle GRAVITAS installations used this root plugin name.
        home / ".gemini/config/plugins/gravitas",
        home / ".gemini/antigravity-cli/plugins/gravitas",
    ]
    native = next((path for path in native_candidates if path.is_dir()), None)
    names = {"gravitas-native", "gravitas"}
    if native:
        try:
            manifest = json.loads((native / "plugin.json").read_text(encoding="utf-8"))
            if isinstance(manifest, dict) and isinstance(manifest.get("name"), str):
                names.add(manifest["name"])
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
    plugin_state = native_plugin_state(names)
    if plugin_state["status"] == "disabled":
        plugin_name = plugin_state.get("name") or (native.name if native else "gravitas-native")
        plugin_action = f"Enable the installed plugin with `agy plugin enable {plugin_name}`."
    elif plugin_state["status"] == "unavailable":
        plugin_action = "Install or check `agy`, then run `agy plugin list --json` to inspect native plugin state."
    elif plugin_state["status"] == "available" and not plugin_state["enabled"]:
        plugin_action = "Install the native bundle with `agy plugin install <path-to>/dist/gravitas-antigravity`."
    elif plugin_state["status"] == "unknown":
        plugin_action = "Run `agy plugin list --json` and check whether the Gravitas plugin is enabled."
    else:
        plugin_action = None
    result = {
        "gravitas_core_detected": (skill_root / "SKILL.md").is_file(),
        "core_path": str(skill_root),
        "canonical_skill_sha256": sha256(skill_root / "SKILL.md"),
        "antigravity_cli_detected": shutil.which("agy") is not None,
        "gravitas_native_detected": native is not None,
        "native_plugin_path": str(native) if native else None,
        "native_plugin_state": plugin_state["status"],
        "native_plugin_enabled": plugin_state["enabled"],
        "native_hooks_available": bool(native and (native / "hooks.json").is_file()),
        "native_plugin_action": plugin_action,
    }
    print(json.dumps(result, indent=2))
    return 0 if result["gravitas_core_detected"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
