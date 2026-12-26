"""Command line interface for Gravitas runtime operations."""
from __future__ import annotations

import argparse
import json
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

MODULE_ROOT = Path(__file__).resolve().parent


def installed_assets_root() -> Path | None:
    """Locate wheel assets in the installation scheme containing this module."""
    module_root = MODULE_ROOT.resolve()
    for scheme in sysconfig.get_scheme_names():
        if not scheme.endswith("_user"):
            continue
        module_paths = {Path(sysconfig.get_path(kind, scheme=scheme)).resolve()
                        for kind in ("purelib", "platlib")}
        if module_root in module_paths:
            candidate = Path(sysconfig.get_path("data", scheme=scheme)) / "share" / "gravitas"
            return candidate if (candidate / "plugins/gravitas-antigravity/scripts").is_dir() else None
    candidate = Path(sys.prefix) / "share" / "gravitas"
    return candidate if (candidate / "plugins/gravitas-antigravity/scripts").is_dir() else None


def runtime_root() -> Path:
    """Resolve runtime assets: checkout first, installed distribution next."""
    checkout = Path.cwd()
    if (checkout / "plugins" / "gravitas-antigravity" / "scripts").is_dir():
        return checkout
    if (MODULE_ROOT / "plugins" / "gravitas-antigravity" / "scripts").is_dir():
        return MODULE_ROOT
    installed = installed_assets_root()
    if installed is not None:
        return installed
    return MODULE_ROOT


def runtime_mode() -> str:
    checkout = Path.cwd()
    if (checkout / "plugins" / "gravitas-antigravity" / "scripts").is_dir():
        return "checkout(cwd)"
    if (MODULE_ROOT / "plugins" / "gravitas-antigravity" / "scripts").is_dir():
        return "checkout(module)"
    if installed_assets_root() is not None:
        return "installed"
    return "unresolved"


ROOT = runtime_root()
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def sessions(root: Path) -> list[Path]:
    directory = root / ".gravitas" / "sessions"
    return sorted((path for path in directory.iterdir() if path.is_dir()), key=lambda path: path.stat().st_mtime, reverse=True) if directory.exists() else []


def _opencode_plugin_matches_source(project: Path, source: Path,
                                    core_source: Path | None = None) -> bool | None:
    """Compare the installed entrypoint and optional shared core with source."""
    installed = project / ".opencode" / "plugins" / "gravitas.js"
    if not installed.is_file() or not source.is_file():
        return None
    try:
        matches = hashlib.sha256(installed.read_bytes()).digest() == hashlib.sha256(source.read_bytes()).digest()
        if core_source is None:
            return matches
        installed_core = project / ".opencode" / "plugins" / "gravitas-core.mjs"
        if not installed_core.is_file() or not core_source.is_file():
            return False
        return matches and hashlib.sha256(installed_core.read_bytes()).digest() == hashlib.sha256(core_source.read_bytes()).digest()
    except OSError:
        return None


def cmd_doctor(args: argparse.Namespace) -> int:
    """Check the effective runtime plus the other two supported contexts.

    Modes: repository checkout (cwd or module dir), installed distribution
    (sys.prefix/share), or a configured user project (cwd with .gravitas/).
    Each scope is reported separately so failures point at the right layer.
    """
    project = Path(getattr(args, "root", ".")).resolve()
    native = ROOT / "plugins" / "gravitas-antigravity"
    adapter = ROOT / "adapters" / "opencode"
    antigravity_cli = _probe_cli_version("agy")
    opencode_cli = _probe_cli_version("opencode")
    from gravitas_init import opencode_plugin_api
    plugin_api = opencode_plugin_api(opencode_cli["version"]) if opencode_cli["probe"] == "ok" else None
    checks: dict[str, bool | str | None] = {
        "mode": runtime_mode(),
        "runtime_root": str(ROOT),
        "python_version": sys.version.split()[0],
        "skill": (ROOT / "skills/gravitas/SKILL.md").is_file(),
        "highstakes_skill": (ROOT / "skills/gravitas-highstakes/SKILL.md").is_file(),
        "plugin_manifest": (native / "plugin.json").is_file(),
        "hooks": (native / "hooks.json").is_file(),
        "plugin_rules": (native / "rules").is_dir(),
        "validator_runner": (SCRIPTS / "validator_runner.py").is_file(),
        "pre_tool_hook": (SCRIPTS / "pre_tool.py").is_file(),
        "post_tool_hook": (SCRIPTS / "post_tool.py").is_file(),
        "post_invocation_hook": (SCRIPTS / "post_invocation.py").is_file(),
        "stop_gate_hook": (SCRIPTS / "stop_gate.py").is_file(),
        "evidence_chain": (SCRIPTS / "evidence_chain.py").is_file(),
        "contract_schema": (ROOT / "schemas" / "contract.json").is_file(),
        "evidence_schema": (ROOT / "schemas" / "evidence.schema.json").is_file(),
        "project_session_store": (project / ".gravitas" / "sessions").is_dir(),
        "adapters": (adapter / "contract-template.json").is_file(),
        "adapter_permissions": (adapter / "permissions" / "balanced.json").is_file(),
        "project_opencode_contract": (project / ".gravitas" / "opencode-contract.json").is_file(),
        "project_opencode_skill": (project / ".agents" / "skills" / "gravitas" / "SKILL.md").is_file(),
        "project_opencode_plugin": (project / ".opencode" / "plugins" / "gravitas.js").is_file(),
        "project_opencode_plugin_core": (project / ".opencode" / "plugins" / "gravitas-core.mjs").is_file(),
        "project_opencode_config": (project / "opencode.json").is_file() or (project / "opencode.jsonc").is_file(),
        "native_bundle_ready": all((ROOT / "dist/gravitas-antigravity" / relative).is_file()
                                   for relative in ("plugin.json", "hooks.json", "SHA256SUMS",
                                                    "skills/gravitas/SKILL.md",
                                                    "skills/gravitas-highstakes/SKILL.md",
                                                    "scripts/pre_tool.py", "scripts/post_tool.py")),
    }
    checks["project_opencode_permission_profile"] = _opencode_permission_profile(project)
    checks["project_opencode_plugin_api"] = plugin_api
    if plugin_api in ("v1", "v2"):
        plugin_sources = [adapter / "plugin" / ("gravitas-v2.js" if plugin_api == "v2" else "gravitas.js")]
        source_matches = [_opencode_plugin_matches_source(
            project, plugin_sources[0], adapter / "plugin" / "gravitas-core.mjs")]
        checks["project_opencode_plugin_matches_source"] = source_matches[0]
    elif plugin_api == "unsupported":
        checks["project_opencode_plugin_matches_source"] = None
    else:
        plugin_sources = [adapter / "plugin" / "gravitas.js",
                          adapter / "plugin" / "gravitas-v2.js"]
        source_matches = [_opencode_plugin_matches_source(
            project, source, adapter / "plugin" / "gravitas-core.mjs") for source in plugin_sources]
        checks["project_opencode_plugin_matches_source"] = (
            True if True in source_matches else False if False in source_matches else None)
    plugin_inventory = _antigravity_plugin_inventory(antigravity_cli["available"])
    native_plugins = [item for item in plugin_inventory.get("plugins", [])
                      if item.get("name") in ("gravitas-native", "gravitas")]
    native_installed = bool(native_plugins) if plugin_inventory["status"] == "available" else None
    native_enabled = (any(item.get("enabled") is True for item in native_plugins)
                      if native_installed is not None else None)
    native_hooks = any(item.get("hook_count", 0) > 0 for item in native_plugins)
    opencode_ready = all((checks["project_opencode_plugin"], checks["project_opencode_plugin_core"],
                          checks["project_opencode_contract"]))
    cli_on_path = shutil.which("gravitas") is not None
    required = ["skill", "highstakes_skill", "plugin_manifest", "hooks", "plugin_rules",
                "validator_runner", "pre_tool_hook", "post_tool_hook", "post_invocation_hook",
                "stop_gate_hook", "evidence_chain", "contract_schema", "evidence_schema"]
    runtime_ready = all(checks[key] for key in required)
    actions = []
    if not antigravity_cli["available"]:
        actions.append({"code": "antigravity_cli_missing", "action": "Install the Antigravity CLI and ensure `agy` is on PATH to use native hooks."})
    elif antigravity_cli["probe"] != "ok":
        actions.append({"code": "antigravity_version_unavailable", "action": "`agy` is on PATH but its version probe failed; run `agy --version` in the host environment."})
    elif plugin_inventory["status"] == "unavailable":
        actions.append({"code": "antigravity_plugin_state_unknown", "action": "Run `agy plugin list --json` to inspect installed plugin state."})
    elif native_installed and not native_enabled:
        plugin_name = native_plugins[0]["name"]
        actions.append({"code": "antigravity_plugin_disabled", "action": f"Enable native enforcement with `agy plugin enable {plugin_name}`."})
    elif not native_installed and checks["native_bundle_ready"]:
        actions.append({"code": "antigravity_plugin_not_installed", "action": "Install the built bundle with `agy plugin install <path-to>/dist/gravitas-antigravity`."})
    if not opencode_cli["available"]:
        actions.append({"code": "opencode_cli_missing", "action": "OpenCode integration is unavailable until `opencode` is installed and on PATH."})
    elif opencode_cli["probe"] != "ok":
        actions.append({"code": "opencode_version_unavailable", "action": "OpenCode is on PATH but its version probe failed; run `opencode --version` in the host environment."})
    elif plugin_api == "unsupported":
        actions.append({"code": "opencode_version_unsupported", "action": "This OpenCode version is outside the pinned Gravitas V1/V2.2.5+ plugin contracts; verify its plugin API before installing the guard."})
    elif not opencode_ready:
        actions.append({"code": "opencode_project_not_initialized", "action": "Run `gravitas init --root <project> --host opencode --profile balanced` to scaffold this project."})
    elif not cli_on_path:
        actions.append({"code": "gravitas_cli_not_on_path", "action": "Install Gravitas in the OpenCode environment and ensure `gravitas` is on PATH for the guard shim."})
    if checks["project_opencode_plugin_matches_source"] is False:
        actions.append({
            "code": "opencode_plugin_stale",
            "action": "Review local edits, then refresh `.opencode/plugins/gravitas.js` and `gravitas-core.mjs` from the selected Gravitas adapter; `gravitas init` preserves existing files.",
        })
    if not runtime_ready:
        actions.append({"code": "runtime_assets_missing", "action": "Reinstall Gravitas or run `gravitas doctor` from a complete checkout."})
    limitations = [
        "OpenCode has no automatic Stop completion hook; use `gravitas proof --verify` or the documented manual completion flow.",
        "Portable skills provide instructions only; enforcement depends on the detected host integration being installed and enabled.",
    ]
    capabilities = {
        "portable_skill_source": checks["skill"],
        "project_skill_installed": checks["project_opencode_skill"],
        "antigravity_native_plugin_installed": native_installed,
        "antigravity_native_plugin_enabled": native_enabled,
        "antigravity_native_hooks": (native_enabled and native_hooks) if native_enabled is not None else None,
        "opencode_project_guard_installed": opencode_ready,
        "opencode_guard_cli_available": opencode_ready and cli_on_path,
        "automatic_completion_gate": (native_enabled and native_hooks) if native_enabled is not None else None,
    }
    result = {
        **checks,
        "status": "blocked" if not runtime_ready else "ready_with_limitations" if actions else "ready",
        "project_root": str(project),
        "runtime": {"mode": checks["mode"], "root": checks["runtime_root"],
                    "python_version": checks["python_version"]},
        "hosts": {
            "antigravity": {"cli": antigravity_cli, "plugin_inventory": plugin_inventory,
                            "gravitas_plugins": native_plugins},
            "opencode": {"cli": opencode_cli,
                         "project_components": {
                             "permission_config": checks["project_opencode_permission_profile"],
                             "plugin_api": checks["project_opencode_plugin_api"],
                             "guard_plugin": checks["project_opencode_plugin"],
                             "guard_plugin_core": checks["project_opencode_plugin_core"],
                             "guard_plugin_matches_source": checks["project_opencode_plugin_matches_source"],
                             "workspace_contract": checks["project_opencode_contract"],
                             "core_skill": checks["project_opencode_skill"],
                         }},
        },
        "components": checks,
        "enabled_capabilities": capabilities,
        "limitations": limitations,
        "actions": actions,
    }
    print(json.dumps(result, indent=2))
    return 0 if runtime_ready else 1


def _probe_cli_version(command: str) -> dict:
    """Run a bounded, isolated version probe without touching user config."""
    executable = shutil.which(command)
    if not executable:
        return {"available": False, "version": None, "probe": "not_found"}
    try:
        with tempfile.TemporaryDirectory(prefix="gravitas-doctor-") as temporary:
            env = os.environ.copy()
            root = Path(temporary)
            env["HOME"] = str(root)
            env["USERPROFILE"] = str(root)
            env["APPDATA"] = str(root / "AppData" / "Roaming")
            env["LOCALAPPDATA"] = str(root / "AppData" / "Local")
            for variable in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
                env[variable] = str(root / variable.lower())
            result = subprocess.run([executable, "--version"], capture_output=True, text=True,
                                    check=False, timeout=5, env=env)
    except subprocess.TimeoutExpired:
        return {"available": True, "version": None, "probe": "timeout"}
    except (OSError, UnicodeDecodeError):
        return {"available": True, "version": None, "probe": "failed"}
    output = (result.stdout or result.stderr).strip()
    first_line = output.splitlines()[0][:160] if output else None
    return {"available": True, "version": first_line if result.returncode == 0 else None,
            "probe": "ok" if result.returncode == 0 and first_line else "failed"}


def _antigravity_plugin_inventory(cli_available: bool) -> dict:
    if not cli_available:
        return {"status": "unavailable", "plugins": []}
    executable = shutil.which("agy")
    if not executable:
        return {"status": "unavailable", "plugins": []}
    try:
        result = subprocess.run([executable, "plugin", "list", "--json"], capture_output=True,
                                text=True, check=False, timeout=5)
        plugins = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired, json.JSONDecodeError):
        plugins = None
    if not isinstance(plugins, list):
        return {"status": "unavailable", "plugins": []}
    safe = []
    for item in plugins:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        safe.append({
            "name": item["name"][:100],
            "enabled": item.get("enabled") if type(item.get("enabled")) is bool else None,
            "source": item.get("source") if isinstance(item.get("source"), str) else None,
            "skills": [name[:100] for name in item.get("skills", []) if isinstance(name, str)]
            if isinstance(item.get("skills"), list) else [],
            "agent_count": len(item.get("agents", [])) if isinstance(item.get("agents"), list) else 0,
            "hook_count": len(item.get("hooks", [])) if isinstance(item.get("hooks"), list) else 0,
        })
    return {"status": "available", "plugins": safe}


def _opencode_permission_profile(project: Path) -> bool | None:
    """Report known JSON permission configuration without rewriting JSONC."""
    path = project / "opencode.json"
    if path.is_file():
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        return isinstance(value, dict) and isinstance(value.get("permission", value.get("permissions")), (dict, list))
    if (project / "opencode.jsonc").is_file():
        return None
    return False


def cmd_bench(args: argparse.Namespace) -> int:
    """Delegate to the GravitasBench CLI (requires a repository checkout)."""
    bench_cli = ROOT / "benchmarks" / "cli.py"
    if not bench_cli.is_file():
        print(json.dumps({"error": "benchmarks/cli.py not found; `gravitas bench` requires a Gravitas repository checkout"}))
        return 1
    import importlib.util
    spec = importlib.util.spec_from_file_location("gravitas_bench_cli", bench_cli)
    if spec is None or spec.loader is None:
        print(json.dumps({"error": f"could not load benchmark CLI spec from {bench_cli}"}))
        return 1
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.main(list(args.bench_args))


def cmd_status(args: argparse.Namespace) -> int:
    root = Path(getattr(args, "root", ".") or ".").resolve()
    found = sessions(root)
    output = []
    for session in found:
        contract_path = session / "contract.json"
        state_path = session / "state.json"
        try:
            contract = json.loads(contract_path.read_text(encoding="utf-8")) if contract_path.exists() else {}
        except (OSError, json.JSONDecodeError):
            contract = {}
        try:
            state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else None
        except (OSError, json.JSONDecodeError):
            state = None
        output.append({
            "session": str(session),
            "name": session.name,
            "contract": contract_path.exists(),
            "mode": contract.get("mode", "") if isinstance(contract, dict) else "",
            "objective": contract.get("objective", "") if isinstance(contract, dict) else "",
            "state": state,
        })
    if getattr(args, "table", False):
        if not output:
            print("No Gravitas sessions found.")
            return 0
        lines = [f"{'SESSION':<28} {'MODE':<10} {'PHASE':<12} OBJECTIVE"]
        for item in output:
            phase = (item["state"] or {}).get("phase", "-") if isinstance(item["state"], dict) else "-"
            obj = " ".join(str(item["objective"] or "-").split())[:50]
            lines.append(f"{item['name'][:28]:<28} {str(item['mode'] or '-')[:10]:<10} {str(phase)[:12]:<12} {obj}")
        print("\n".join(lines))
        return 0
    print(json.dumps(output, indent=2))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    target = Path(args.session_dir) / "evidence.jsonl"
    try:
        from evidence_chain import backfill_anchors, verify_with_anchor
    except ModuleNotFoundError:
        print(json.dumps({"valid": False, "reason": f"runtime assets not found under {ROOT}; reinstall gravitas or run from a checkout", "ledger": str(target)}))
        return 1
    if args.backfill_anchors:
        ok, detail = backfill_anchors(Path(args.session_dir))
        if not ok:
            print(json.dumps({"valid": False, "backfilled": False, "reason": detail, "ledger": str(target)}))
            return 1
        valid, reason = verify_with_anchor(Path(args.session_dir))
        print(json.dumps({"valid": valid, "backfilled": True, "reason": reason, "ledger": str(target)}))
        return 0 if valid else 1
    valid, reason = verify_with_anchor(Path(args.session_dir))
    print(json.dumps({"valid": valid, "reason": reason, "ledger": str(target)}))
    return 0 if valid else 1


def cmd_gc(args: argparse.Namespace) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=args.older_than_days)
    removed = []
    for session in sessions(Path.cwd()):
        modified = datetime.fromtimestamp(session.stat().st_mtime, timezone.utc)
        if modified < cutoff:
            if args.apply:
                shutil.rmtree(session)
            removed.append(str(session))
    print(json.dumps({"would_remove" if not args.apply else "removed": removed}))
    return 0


def cmd_formalize(args: argparse.Namespace) -> int:
    """Validate and promote a provisional root session to a formal task contract."""
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    try:
        if args.contract:
            contract = json.loads(Path(args.contract).read_text(encoding="utf-8"))
        else:
            contract = json.loads(args.contract_json)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        print(json.dumps({"error": f"could not load contract: {error}"}))
        return 1
    try:
        from init_session import formalize_session, resolve_formalize_target
        session_dir = resolve_formalize_target(
            workspace=args.workspace,
            session_dir=args.session_dir,
            conversation_id=args.conversation_id,
            task_id=args.task_id,
            create=args.create,
        )
        result = formalize_session(
            session_dir,
            contract,
            task_id=args.task_id,
            create=args.create,
            replace=args.replace,
        )
    except (OSError, ValueError) as error:
        print(json.dumps({"error": str(error)}))
        return 1
    print(json.dumps(result, indent=2))
    return 0


def cmd_cancel_children(args: argparse.Namespace) -> int:
    """Revoke active child authority for a parent session in this workspace."""
    session_dir = Path(args.session_dir).resolve()
    sessions_root = (Path.cwd() / ".gravitas" / "sessions").resolve()
    if session_dir.parent != sessions_root or not (session_dir / "state.json").is_file():
        print(json.dumps({"error": "session_dir must name a session under this workspace's .gravitas/sessions"}))
        return 1
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    try:
        from child_session import cancel_children
        cancelled = cancel_children(
            session_dir,
            child_key=args.child_key,
            reason=args.reason,
            allow_already_terminal=args.if_active,
        )
    except (OSError, ValueError) as error:
        print(json.dumps({"error": str(error)}))
        return 1
    print(json.dumps({"session_dir": str(session_dir), "cancelled": cancelled,
                      "processes_stopped": False}, indent=2))
    return 0


def cmd_reconcile_children(args: argparse.Namespace) -> int:
    """Inspect or explicitly reconcile orphaned child-session registrations."""
    session_dir = Path(args.session_dir).resolve()
    sessions_root = (Path.cwd() / ".gravitas" / "sessions").resolve()
    if session_dir.parent != sessions_root or not (session_dir / "state.json").is_file():
        print(json.dumps({"error": "session_dir must name a session under this workspace's .gravitas/sessions"}))
        return 1
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    try:
        from child_session import child_session_status, reconcile_orphaned_children
        if args.dry_run and args.child_key is None and args.active_id is None and not args.no_active:
            print(json.dumps({
                "session_dir": str(session_dir),
                "dry_run": True,
                "children": child_session_status(session_dir),
                "processes_stopped": False,
            }, indent=2))
            return 0
        active_ids: list[str] | None
        if args.no_active:
            active_ids = []
        elif args.active_id is not None:
            active_ids = list(args.active_id)
        else:
            active_ids = None
        result = reconcile_orphaned_children(
            session_dir,
            active_ids=active_ids,
            child_key=args.child_key,
            reason=args.reason,
            dry_run=args.dry_run,
        )
    except (OSError, ValueError) as error:
        print(json.dumps({"error": str(error)}))
        return 1
    result["session_dir"] = str(session_dir)
    result["processes_stopped"] = False
    print(json.dumps(result, indent=2))
    return 0


def cmd_job(args: argparse.Namespace) -> int:
    """Manage supervised long-running jobs with persistent logs and Job Objects."""
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    from process_runtime import (
        DuplicateJobError,
        JobBreakawayDeniedError,
        cancel_job,
        job_status,
        probe_job_object,
        start_job,
    )
    if args.job_action == "probe":
        print(json.dumps(probe_job_object(), indent=2))
        return 0
    session_dir = Path(args.session_dir).resolve()
    sessions_root = (Path.cwd() / ".gravitas" / "sessions").resolve()
    if session_dir.parent != sessions_root or not (session_dir / "state.json").is_file():
        print(json.dumps({"error": "session_dir must name a session under this workspace's .gravitas/sessions"}))
        return 1
    try:
        if args.job_action == "start":
            from gravitas_action import confine_cwd
            command = args.command[1:] if args.command[:1] == ["--"] else args.command
            if not command:
                print(json.dumps({"error": "pass the job command after --"}))
                return 2
            confined = confine_cwd(args.cwd)
            result = start_job(
                session_dir,
                command,
                cwd=confined,
                timeout=args.timeout,
                job_key=args.job_key,
                detach=args.detach,
            )
            print(json.dumps(result, indent=2))
            return 0
        if args.job_action == "status":
            result = job_status(session_dir, job_id=args.job_id)
            print(json.dumps(result, indent=2))
            return 0
        if args.job_action == "cancel":
            result = cancel_job(session_dir, args.job_id, reason=args.reason)
            print(json.dumps(result, indent=2))
            return 0
    except DuplicateJobError as error:
        print(json.dumps({"error": str(error), "existing_job": error.existing_job}))
        return 2
    except (JobBreakawayDeniedError, OSError, ValueError) as error:
        print(json.dumps({"error": str(error)}))
        return 1
    return 1


def cmd_validator(args: argparse.Namespace) -> int:
    if args.native:
        print("The --native validator form must be intercepted by the Antigravity PreToolUse hook.", file=sys.stderr)
        return 2
    command = [sys.executable, str(SCRIPTS / "validator_runner.py"), "--session-dir", args.session_dir, "--validator-id", args.validator_id]
    for criterion in args.criterion_id:
        command.extend(["--criterion-id", criterion])
    user_command = args.command[1:] if args.command[:1] == ["--"] else args.command
    command.extend(["--", *user_command])
    return subprocess.run(command, check=False).returncode


def cmd_decide(args: argparse.Namespace) -> int:
    """Emit a machine-readable planning-policy record from signals JSON."""
    try:
        from gravitas_policy import decide
    except ModuleNotFoundError:
        print(json.dumps({"error": f"runtime assets not found under {ROOT}; reinstall gravitas or run from a checkout"}))
        return 1
    if args.signals:
        try:
            signals = json.loads(args.signals)
        except json.JSONDecodeError as error:
            print(json.dumps({"error": f"signals is not valid JSON: {error}"}))
            return 1
    else:
        signals = {}
    if not isinstance(signals, dict):
        print(json.dumps({"error": "signals must be a JSON object"}))
        return 1
    if getattr(args, "changed", None):
        try:
            from gravitas_repo import scout_context
            scout = scout_context(Path(args.root), args.changed,
                                  symptom=args.symptom,
                                  budget_lines=args.budget_lines)
        except (OSError, RuntimeError, ValueError) as error:
            print(json.dumps({"error": str(error)}))
            return 1
        if scout.get("status") != "ok":
            print(json.dumps({"error": "scout could not resolve current context", "scout": scout}))
            return 1
        paths = {item["path"] for item in scout["files"]}
        targets = set(scout["targets"])
        try:
            existing_files = int(signals.get("files", 1))
        except (TypeError, ValueError):
            existing_files = 1
        signals["files"] = max(existing_files, len(paths))
        if paths - targets:
            signals["dependent_files"] = True
        if scout["dropped"] and signals.get("uncertainty", "low") == "low":
            signals["uncertainty"] = "medium"
    print(json.dumps(decide(signals), indent=2))
    return 0


def cmd_scout(args: argparse.Namespace) -> int:
    """Emit bounded, hash-bound repository context candidates."""
    try:
        from gravitas_repo import scout_context
        result = scout_context(Path(args.root), args.changed, symptom=args.symptom,
                              budget_lines=args.budget_lines)
    except (OSError, RuntimeError, ValueError) as error:
        print(json.dumps({"status": "unavailable", "error": str(error)}))
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result.get("status") == "ok" else 1


def cmd_summarize(args: argparse.Namespace) -> int:
    try:
        from gravitas_context import summarize_session
    except ModuleNotFoundError:
        print(json.dumps({"error": f"runtime assets not found under {ROOT}; reinstall gravitas or run from a checkout"}))
        return 1
    session_dir = Path(args.session_dir)
    if not (session_dir / "contract.json").exists() and not (session_dir / "state.json").exists():
        print(json.dumps({"error": f"not a Gravitas session directory: {session_dir}"}))
        return 1
    try:
        summary = summarize_session(session_dir, max_tokens=args.max_tokens)
    except ValueError as error:
        print(json.dumps({"error": str(error)}))
        return 1
    print(json.dumps(summary, indent=2))
    if summary.get("budget", {}).get("status") == "budget_conflict":
        return 1
    return 0


def cmd_disclose(args: argparse.Namespace) -> int:
    """Serve a bounded symbol, line-range, or chunk from a workspace file."""
    try:
        from gravitas_context import disclose_file
    except ModuleNotFoundError:
        print(json.dumps({"error": f"runtime assets not found under {ROOT}; reinstall gravitas or run from a checkout"}))
        return 1
    try:
        result = disclose_file(
            Path(args.root),
            args.path,
            symbol=args.symbol,
            start_line=args.start_line,
            end_line=args.end_line,
            chunk=args.chunk,
            chunk_lines=args.chunk_lines,
            continuation_token=args.continuation_token,
        )
    except (OSError, ValueError, RuntimeError, SyntaxError) as error:
        print(json.dumps({"error": str(error)}))
        return 1
    print(json.dumps(result, indent=2))
    return 0


def cmd_trace_lint(args: argparse.Namespace) -> int:
    """Inspect bounded session logs for deterministic, non-gating patterns."""
    try:
        from gravitas_trace import lint_trace
    except ModuleNotFoundError:
        print(json.dumps({"error": f"runtime assets not found under {ROOT}; reinstall gravitas or run from a checkout"}))
        return 1
    try:
        result = lint_trace(Path(args.session_dir), max_events=args.max_events,
                            max_bytes=args.max_bytes, max_tool_calls=args.max_tool_calls)
    except ValueError:
        print(json.dumps({"status": "unavailable", "reason": "invalid_trace_limits", "diagnostic_only": True}))
        return 2
    print(json.dumps(result, indent=2))
    return 1 if result.get("status") == "unavailable" else 0


def cmd_context(args: argparse.Namespace) -> int:
    try:
        from impact_graph import verification_context
    except ModuleNotFoundError:
        print(json.dumps({"error": f"runtime assets not found under {ROOT}; reinstall gravitas or run from a checkout"}))
        return 1
    if args.input_budget is not None:
        if not args.session_dir:
            print(json.dumps({"error": "--session-dir is required with --input-budget"}))
            return 1
        from gravitas_context import compile_context
        try:
            result = compile_context(Path(args.root), Path(args.session_dir), args.changed,
                                     args.depth, args.input_budget,
                                     1024 if args.output_budget is None else args.output_budget,
                                     instruction_paths=args.instruction,
                                     disclosure=args.disclosure,
                                     disclosure_lines=args.disclosure_lines,
                                     symptom=args.symptom)
        except (OSError, ValueError, RuntimeError) as error:
            print(json.dumps({"error": str(error)}))
            return 1
        print(json.dumps(result, indent=2))
        return 0 if result["status"] == "ok" else 1
    if args.session_dir or args.output_budget is not None or args.instruction or args.disclosure:
        print(json.dumps({"error": "--input-budget is required with session, output budget, or disclosure options"}))
        return 1
    print(json.dumps(verification_context(Path(args.root), args.changed, args.depth), indent=2))
    return 0


def cmd_validators(args: argparse.Namespace) -> int:
    try:
        from gravitas_verify import discover_validators, escalation_plan
        from gravitas_repo import context_for, get_index
        from impact_graph import _normalize_changed
    except ModuleNotFoundError:
        print(json.dumps({"error": f"runtime assets not found under {ROOT}; reinstall gravitas or run from a checkout"}))
        return 1
    root = Path(args.root)
    catalog = discover_validators(root)
    related: dict = {}
    graph_uncertainty = []
    if args.changed:
        try:
            index = get_index(root)
            graph_uncertainty.extend(index.get("limitations", []))
            for target in args.changed:
                normalized = _normalize_changed(root, target)
                if normalized is None or normalized not in index.get("files", {}):
                    graph_uncertainty.append({"reason": "target-not-indexed", "target": target})
                    continue
                context = context_for(index, [normalized], "dependency")
                related[target] = [p for p in context["files"] if p != normalized]
                if context["omitted_files"]:
                    graph_uncertainty.append({"reason": "dependency-context-truncated", "target": target})
        except OSError:
            graph_uncertainty.append({"reason": "index-unavailable"})
    print(json.dumps({
        "catalog": catalog,
        "plan": escalation_plan(
            catalog, verification_depth=args.depth, changed=args.changed,
            related=related, failure_evidence=args.failure_evidence,
            release_context=args.release, graph_uncertainty=graph_uncertainty),
    }, indent=2))
    return 0


def cmd_repro(args: argparse.Namespace) -> int:
    command = [sys.executable, str(SCRIPTS / "repro_runner.py"),
               "--session-dir", args.session_dir, "--criterion-id", args.criterion_id,
               "--phase", args.phase, "--cwd", args.cwd]
    if args.reproducer_id:
        command.extend(["--reproducer-id", args.reproducer_id])
    if args.hypothesis_id:
        command.extend(["--hypothesis-id", args.hypothesis_id])
    if args.sample_id:
        command.extend(["--sample-id", args.sample_id])
    if args.unreproducible:
        command.extend(["--unreproducible", "--reason", args.reason])
        return subprocess.run(command, check=False).returncode
    user_command = args.command[1:] if args.command[:1] == ["--"] else args.command
    command.extend(["--", *user_command])
    return subprocess.run(command, check=False).returncode


def cmd_recovery(args: argparse.Namespace) -> int:
    """Record a bounded recovery hypothesis, patch sample, or failure class."""
    from recovery_loop import add_hypothesis, add_sample, classify_sample, status
    try:
        if args.recovery_action == "hypothesis":
            result = add_hypothesis(
                args.session_dir, hypothesis_id=args.hypothesis_id, claim=args.claim,
                discriminator=args.discriminator, criterion_id=args.criterion_id,
                reproducer_id=args.reproducer_id, failure_class=args.failure_class)
        elif args.recovery_action == "sample":
            result = add_sample(args.session_dir, args.hypothesis_id)
        elif args.recovery_action == "classify":
            result = classify_sample(args.session_dir, args.hypothesis_id,
                                     args.sample_id, args.failure_class)
        else:
            result = status(args.session_dir)
    except (OSError, ValueError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


def cmd_resolve_failure(args: argparse.Namespace) -> int:
    """Mark a failed-approach fingerprint resolved after its cause is gone.

    Appends a resolution marker to failures.jsonl; pre_tool then stops
    banning that exact fingerprint. The original failure record is kept.
    """
    from datetime import datetime, timezone
    session_dir = Path(args.session_dir)
    if not session_dir.is_dir():
        print(json.dumps({"ok": False, "error": f"not a session directory: {session_dir}"}))
        return 1
    if not args.fingerprint or not args.reason:
        print(json.dumps({"ok": False, "error": "fingerprint and reason are both required"}))
        return 1
    failures_path = session_dir / "failures.jsonl"
    failures = []
    if failures_path.exists():
        for line in failures_path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict):
                failures.append(entry)

    original = next((entry for entry in reversed(failures)
                     if entry.get("fingerprint") == args.fingerprint
                     and entry.get("resolved") is not True), None)
    if original is None:
        print(json.dumps({"ok": False, "error": "no unresolved failure matches that fingerprint"}))
        return 1

    input_summary = original.get("input_summary", {})
    target_files = list(args.file)
    if isinstance(input_summary, dict):
        for key in ("TargetFile", "target_file", "filePath", "path", "AbsolutePath"):
            value = input_summary.get(key)
            if isinstance(value, str) and value:
                target_files.append(value)
    target_files = sorted(set(target_files))
    if not target_files:
        print(json.dumps({
            "ok": False,
            "error": "could not determine the failed action's target; supply --file before resolving",
        }))
        return 1

    criterion_ids = set(args.criterion_id)
    command = input_summary.get("CommandLine", input_summary.get("command", "")) if isinstance(input_summary, dict) else ""
    contract_path = session_dir / "contract.json"
    if contract_path.exists():
        try:
            contract = json.loads(contract_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            contract = {}
        if isinstance(contract, dict):
            declared_criteria = {
                item.get("id") for item in contract.get("acceptance_criteria", [])
                if isinstance(item, dict) and isinstance(item.get("id"), str)
            }
            unknown_criteria = criterion_ids - declared_criteria
            if unknown_criteria:
                print(json.dumps({
                    "ok": False,
                    "error": "unknown criterion ID(s): " + ", ".join(sorted(unknown_criteria)),
                }))
                return 1
            validators = contract.get("validators", [])
            if not isinstance(validators, list):
                validators = []
            for validator in validators:
                declared_command = validator.get("command") if isinstance(validator, dict) else None
                if (isinstance(command, str)
                        and isinstance(declared_command, list)
                        and all(isinstance(part, str) for part in declared_command)
                        and command.strip() in (
                            shlex.join(declared_command),
                            subprocess.list2cmdline(declared_command),
                        )):
                    criterion_ids.update(
                        identifier for identifier in validator.get("criterion_ids", [])
                        if isinstance(identifier, str)
                    )
            undeclared = criterion_ids - declared_criteria
            if undeclared:
                print(json.dumps({
                    "ok": False,
                    "error": "validator references unknown criterion ID(s): "
                    + ", ".join(sorted(undeclared)),
                }))
                return 1

    resolved_at = datetime.now(timezone.utc).isoformat()
    resolution_id = hashlib.sha256(
        f"{args.fingerprint}\0{resolved_at}\0{args.reason}".encode("utf-8")
    ).hexdigest()[:16]
    marker = {
        "fingerprint": args.fingerprint,
        "resolved": True,
        "resolution_id": resolution_id,
        "reason": args.reason,
        "timestamp": resolved_at,
        "required_reads": target_files,
        "criterion_ids": sorted(criterion_ids),
    }
    # Ledger-first ordering: the anchored evidence record must exist before
    # its failure-log marker. If anchoring the record fails, no marker is
    # written, so verification can never see an orphan "resolution metadata
    # is not anchored" deficit.
    try:
        from evidence_chain import append_evidence
        append_evidence(session_dir, {
            "source": "failure_resolution",
            "fingerprint": args.fingerprint,
            "resolution_id": resolution_id,
            "required_reads": target_files,
            "criterion_ids": sorted(criterion_ids),
            "reason": args.reason,
            "timestamp": resolved_at,
        })
    except (ModuleNotFoundError, OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": f"resolution marker could not be anchored: {error}"}))
        return 1
    with failures_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(marker) + "\n")
    print(json.dumps({"ok": True, "fingerprint": args.fingerprint,
                      "resolution_id": resolution_id,
                      "required_reads": target_files,
                      "criterion_ids": sorted(criterion_ids)}))
    return 0


def cmd_edge_cases(args: argparse.Namespace) -> int:
    try:
        from gravitas_verify import expand_cases
    except ModuleNotFoundError:
        print(json.dumps({"error": f"runtime assets not found under {ROOT}; reinstall gravitas or run from a checkout"}))
        return 1
    try:
        seeds = json.loads(args.seeds)
    except json.JSONDecodeError as error:
        print(json.dumps({"error": f"seeds is not valid JSON: {error}"}))
        return 1
    if not isinstance(seeds, list):
        print(json.dumps({"error": "seeds must be a JSON array"}))
        return 1
    print(json.dumps(expand_cases(seeds), indent=2))
    return 0


def cmd_adversarial_verify(args: argparse.Namespace) -> int:
    try:
        from adversarial_verifier import adversarial_verify
    except ModuleNotFoundError:
        print(json.dumps({"error": f"runtime assets not found under {ROOT}; reinstall gravitas or run from a checkout"}))
        return 1
    try:
        seeds = json.loads(args.seeds) if args.seeds else None
    except json.JSONDecodeError as error:
        print(json.dumps({"error": f"seeds is not valid JSON: {error}"}))
        return 1
    result = adversarial_verify(
        Path(args.cwd).resolve(),
        args.target,
        function_name=args.function,
        property_kind=args.property_kind,
        seeds=seeds,
        enabled=True if args.enable else None,
        timeout=args.timeout,
        output_cap=args.output_cap,
    )
    print(json.dumps(result, indent=2))
    if result.get("verdict") == "FAIL":
        return 1
    return 0


OPENCODE_TOOL_MAP = {
    "read": ("view_file", lambda a: {"AbsolutePath": a.get("filePath", a.get("path", ""))}),
    "edit": ("write_to_file", lambda a: {"TargetFile": a.get("filePath", a.get("path", ""))}),
    "write": ("write_to_file", lambda a: {"TargetFile": a.get("filePath", a.get("path", ""))}),
    "patch": ("replace_file_content", lambda a: {"target_file": a.get("filePath", a.get("path", ""))}),
    "bash": ("run_command", lambda a: {"CommandLine": a.get("command", "")}),
    "grep": ("grep_search", lambda a: dict(a)),
    "glob": ("find_by_name", lambda a: dict(a)),
    "list": ("list_dir", lambda a: dict(a)),
}


def _opencode_tool(tool: str, args: dict) -> tuple[str, dict]:
    mapped = OPENCODE_TOOL_MAP.get(tool)
    if mapped is None:
        return tool, args if isinstance(args, dict) else {}
    name, convert = mapped
    return name, convert(args if isinstance(args, dict) else {})


def _load_opencode_reads(contract_path: Path, session_id: str) -> set:
    """Load recorded OpenCode reads for read-before-write enforcement.

    The OpenCode shim appends session, file and content-hash rows to
    ``.gravitas/opencode-reads.jsonl`` (cwd first, contract dir fallback).
    Rows from other sessions never satisfy this session's read check
    (exact session match; empty-session rows only match session-less
    checks). Corrupt lines are skipped; a missing file means no reads.
    """
    candidates = [
        Path.cwd() / ".gravitas" / "opencode-reads.jsonl",
        contract_path.parent / "opencode-reads.jsonl",
    ]
    from evidence_chain import file_sha256

    reads: set = set()
    seen: set = set()
    for candidate in candidates:
        if str(candidate) in seen:
            continue
        seen.add(str(candidate))
        try:
            if not candidate.exists():
                continue
            for line in candidate.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(row, dict) or not row.get("file"):
                    continue
                if row.get("session") != session_id:
                    continue
                path = row["file"]
                if (isinstance(path, str) and isinstance(row.get("file_sha256"), str)
                        and file_sha256(Path(path)) == row["file_sha256"]):
                    reads.add(path)
        except OSError:
            continue
    return reads


def opencode_session_evidence(root: Path, session_id: str) -> list[dict]:
    """Load completion and validator evidence without crossing OpenCode sessions."""
    if not session_id:
        return []
    from gravitas_evidence import opencode_completion_writes

    safe_id = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
    evidence_path = root / ".gravitas" / "sessions" / f"opencode-{safe_id}" / "evidence.jsonl"
    entries = []
    if evidence_path.exists():
        for line in evidence_path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict):
                entries.append(entry)
    completions = opencode_completion_writes(
        root / ".gravitas" / "opencode-completions.jsonl", session_id
    )
    return entries + completions


def cmd_claude_hook(args: argparse.Namespace) -> int:
    from gravitas_claude import handle_hook

    try:
        payload = json.load(sys.stdin)
    except (ValueError, TypeError):
        payload = None
    print(json.dumps(handle_hook(args.event, payload)))
    return 0


def cmd_guard(args: argparse.Namespace) -> int:
    """One policy decision for a host envelope on stdin/--envelope.

    Policy states (reported as ``policy_state``):
    active (contract ok), unconfigured (contract file missing),
    degraded (contract corrupt/invalid or mode unknown), disabled (never
    emitted here; no disable flag exists). Mutating actions are denied
    fail-closed unless the contract is valid and permits them. Read-only
    actions may pass with a warning so diagnostics stay usable.
    """
    try:
        from gravitas_action import HostEnvelope, normalize, workspace_roots
        from gravitas_policy import action_fingerprint, evaluate_action
    except ModuleNotFoundError:
        print(json.dumps({"decision": "deny", "policy_state": "degraded",
                          "reason": f"runtime assets not found under {ROOT}; reinstall gravitas or run from a checkout"}))
        return 0
    raw = args.envelope or sys.stdin.read()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        print(json.dumps({"decision": "deny", "policy_state": "active", "reason": "guard could not parse the envelope; denied fail-closed"}))
        return 0
    if not isinstance(data, dict) or not isinstance(data.get("tool"), str):
        print(json.dumps({"decision": "deny", "policy_state": "active", "reason": "guard envelope has no tool"}))
        return 0
    envelope = HostEnvelope(tool=data["tool"], args=data.get("args", {}),
                            conversation_id=data.get("conversation_id", ""),
                            workspace_roots=data.get("workspace_roots", []),
                            host=data.get("host", ""), event=data.get("event", "before_action"))
    if envelope.host == "opencode":
        # OpenCode tool vocabulary onto the normalized model. Unknown tools
        # stay unmapped: visible (kind "other"), allowed with a warning.
        envelope.tool, envelope.args = _opencode_tool(envelope.tool, envelope.args)
    if not isinstance(envelope.args, dict):
        print(json.dumps({"decision": "deny", "policy_state": "active",
                          "reason": "guard envelope args must be an object; denied fail-closed"}))
        return 0
    # Empty mutating payloads fail closed: an adapter that drops arguments
    # must never turn a write/shell into an allow.
    if envelope.tool in ("write_to_file", "replace_file_content",
                         "multi_replace_file_content", "run_command") and not envelope.args:
        print(json.dumps({"decision": "deny", "policy_state": "active",
                          "reason": f"mutating tool {envelope.tool} arrived with no arguments; denied fail-closed"}))
        return 0
    contract_path = Path(args.contract) if args.contract else Path.cwd() / ".gravitas" / "opencode-contract.json"
    policy_state = "active"
    contract_warning = ""
    try:
        contract = json.loads(contract_path.read_text(encoding="utf-8")) if contract_path.exists() else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        contract = None
        policy_state = "degraded"
        contract_warning = f"contract {contract_path} could not be read as valid JSON ({error}); mutating actions denied"
    if contract is None and not contract_warning:
        policy_state = "unconfigured"
        contract_warning = (f"no contract at {contract_path}; mutating actions denied. "
                            "Run `gravitas init` to create one")
        contract = {}
    if contract is None:
        contract = {}
    elif not isinstance(contract, dict):
        policy_state = "degraded"
        contract_warning = f"contract {contract_path} is not an object; mutating actions denied"
        contract = {}
    from gravitas_policy import MODES, MODE_ALIASES, normalize_mode
    raw_mode = contract.get("mode", "implement")
    if raw_mode not in MODES and raw_mode not in MODE_ALIASES:
        policy_state = "degraded" if policy_state == "active" else policy_state
        contract_warning = (contract_warning + " " if contract_warning else "") + \
            f"unknown mode {raw_mode!r}; denied fail-closed. Valid modes: {sorted(MODES)}"
        print(json.dumps({"decision": "deny", "policy_state": policy_state,
                          "reason": contract_warning.strip()}))
        return 0
    action = normalize(envelope.tool, envelope.args)
    mutating = action.kind == "write" or action.mutation != "none"
    if policy_state in ("unconfigured", "degraded") and mutating:
        print(json.dumps({"decision": "deny", "policy_state": policy_state,
                          "reason": contract_warning or "contract unavailable; denied fail-closed"}))
        return 0
    session_id = str(data.get("conversation_id", "") or data.get("sessionID", "")
                     or data.get("session_id", ""))
    reads = _load_opencode_reads(contract_path, session_id) if envelope.host == "opencode" else set()
    decision, reason = evaluate_action(
        action, mode=normalize_mode(contract.get("mode", "implement")),
        allowed_scope=contract.get("allowed_write_scope", []),
        forbidden_scope=contract.get("forbidden_scope", []), reads=reads,
        failed_fingerprints=set(), roots=workspace_roots(envelope),
        fingerprint=action_fingerprint(envelope.tool, envelope.args))
    out: dict[str, object] = {"decision": "deny" if decision == "force_ask" else decision,
           "policy_state": policy_state}
    if reason:
        out["reason"] = reason
    if envelope.host == "opencode" and envelope.conversation_id:
        from gravitas_evidence import criterion_states
        states = criterion_states(
            contract, opencode_session_evidence(Path.cwd(), envelope.conversation_id)
        )
        stale = sorted(
            identifier for identifier, info in states.items()
            if info.get("stale_owned", 0) > 0
        )
        if stale:
            out["stale_validator_criteria"] = stale
    if contract_warning and out["decision"] == "allow":
        out["warning"] = contract_warning
    if envelope.tool not in ("view_file", "grep_search", "find_by_name", "list_dir",
                             "read_url_content", "search_web", "write_to_file",
                             "replace_file_content", "multi_replace_file_content",
                             "run_command") and out["decision"] == "allow":
        existing_warning = out.get("warning")
        prefix = existing_warning if isinstance(existing_warning, str) else ""
        out["warning"] = f"{prefix} unknown tool; allowed as visible-only (kind=other)".strip()
    print(json.dumps(out))
    return 0


def find_source_root() -> Path | None:
    # Templates ship with the checkout and inside the wheel (share/gravitas).
    for candidate in (MODULE_ROOT, installed_assets_root(), ROOT):
        if candidate is not None and (candidate / "adapters" / "opencode" / "contract-template.json").exists():
            return candidate
    return None


def cmd_init(args: argparse.Namespace) -> int:
    """Scaffold host configuration in a project directory."""
    from gravitas_manage import load_manifest, record_initialized

    root = Path(args.root).resolve()
    source_root = find_source_root()
    if source_root is None:
        print(json.dumps({"ok": False, "error": "adapter templates not found; reinstall gravitas"}))
        return 1
    try:
        load_manifest(root)
    except (OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 1

    def initialize_opencode() -> dict:
        from gravitas_init import init_opencode
        version = None
        if shutil.which("opencode"):
            probe = _probe_cli_version("opencode")
            if probe["probe"] != "ok":
                return {"ok": False, "error": "OpenCode is installed but its version could not be verified; no adapter was installed."}
            version = probe["version"]
        return init_opencode(root, profile=args.profile, source_root=source_root,
                             opencode_version=version)

    if args.host == "opencode":
        result = initialize_opencode()
    elif args.host == "antigravity":
        from gravitas_init import init_antigravity
        result = init_antigravity(root, source_root=source_root)
    elif args.host == "claude-code":
        from gravitas_init import init_claude_code
        result = init_claude_code(root, source_root=source_root)
    else:
        from gravitas_init import detect_hosts, init_antigravity, init_claude_code
        hosts = detect_hosts(root) or ["opencode"]
        results = []
        for host in hosts:
            if host == "opencode":
                results.append(initialize_opencode())
            elif host == "claude-code":
                results.append(init_claude_code(root, source_root=source_root))
            else:
                results.append(init_antigravity(root, source_root=source_root))
        result = {"ok": all(r.get("ok") for r in results), "hosts": hosts, "results": results}
    try:
        record_initialized(root, result.get("results", [result]))
    except (OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": f"could not record managed files: {error}"}))
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


def _md_inline(value: object) -> str:
    """Normalize arbitrary text into a safe single-line Markdown fragment."""
    return " ".join(str(value or "").replace("`", "'").split())


def _format_explain_markdown(summary: dict, states: dict, deficit: list) -> str:
    """Format a session explanation as GitHub-flavored Markdown."""
    lines = [
        f"## Gravitas Session: `{_md_inline(summary.get('session', ''))}`",
        "",
        f"- **Mode:** `{_md_inline(summary.get('mode', ''))}` | **Phase:** `{_md_inline(summary.get('phase', ''))}`",
        f"- **Objective:** {_md_inline(summary.get('objective', ''))}",
        "",
        "### Acceptance Criteria",
    ]
    if states:
        for identifier, info in states.items():
            status = str(info.get("status", "PENDING"))
            checked = "x" if status == "PASS" else " "
            statement = _md_inline(info.get("statement", ""))
            lines.append(f"- [{checked}] **{_md_inline(identifier)}** (`{_md_inline(status)}`): {statement}")
    else:
        lines.append("- _No acceptance criteria recorded._")

    lines.extend(["", "### Evidence Deficit"])
    if deficit:
        for item in deficit:
            lines.append(
                f"- **{_md_inline(item['criterion'])}** (`{_md_inline(item['status'])}`): {_md_inline(item['needed'])}"
            )
    else:
        lines.append("No evidence deficit. Ready for the completion gate.")

    failed = summary.get("failed_approaches", [])
    if failed:
        lines.extend(["", f"### Failed Approaches ({len(failed)} -- do not retry identically)"])
        for entry in failed[:5]:
            cause = _md_inline(str(entry.get("cause", ""))[:120])
            lines.append(f"- `{_md_inline(entry.get('tool', ''))}`: {cause}")

    if summary.get("next_action"):
        lines.extend(["", "### Next Action", _md_inline(summary["next_action"])])
    return "\n".join(lines)


def cmd_manage(args: argparse.Namespace) -> int:
    from gravitas_manage import manage

    source = find_source_root()
    if source is None and args.subcommand == "upgrade":
        print(json.dumps({"ok": False, "error": "adapter templates not found; reinstall gravitas"}))
        return 1
    try:
        result = manage(Path(args.root), source or ROOT, args.subcommand, apply=args.apply)
    except (OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 1
    print(json.dumps(result, indent=2))
    return 0


def cmd_explain(args: argparse.Namespace) -> int:
    """Render what a session is, what is proven, and what is next."""
    try:
        from gravitas_context import summarize_session
        from gravitas_evidence import evidence_deficit
    except ModuleNotFoundError:
        print(json.dumps({"error": f"runtime assets not found under {ROOT}"}))
        return 1
    session_dir = Path(args.session_dir)
    if not session_dir.is_dir():
        message = f"not a session directory: {session_dir}"
        print(json.dumps({"error": message}) if args.json else message)
        return 1
    summary = summarize_session(session_dir)
    contract_path = session_dir / "contract.json"
    try:
        contract = json.loads(contract_path.read_text(encoding="utf-8")) if contract_path.exists() else {}
    except json.JSONDecodeError:
        contract = {}
    states = summary.get("acceptance_criteria", {})
    deficit = evidence_deficit(contract if isinstance(contract, dict) else {}, {
        key: {"statement": value.get("statement", key), "status": value.get("status", "PENDING"),
              "stale_owned": 0}
        for key, value in states.items()})
    if args.json:
        rendered = json.dumps({**summary, "deficit": deficit}, indent=2)
    elif getattr(args, "markdown", False):
        rendered = _format_explain_markdown(summary, states, deficit)
    else:
        lines = [
            f"Session: {summary.get('session')}  (mode={summary.get('mode')}, phase={summary.get('phase')})",
            f"Objective: {summary.get('objective')}",
            "",
            "Acceptance criteria:",
        ]
        for identifier, info in states.items():
            lines.append(f"  [{info.get('status', 'PENDING')}] {identifier}: {info.get('statement', '')}")
        if deficit:
            lines.append("")
            lines.append("Evidence deficit (what to do next):")
            for item in deficit:
                lines.append(f"  - {item['criterion']} ({item['status']}): {item['needed']}")
        else:
            lines.append("")
            lines.append("No evidence deficit. Ready for the completion gate.")
        failed = summary.get("failed_approaches", [])
        if failed:
            lines.append("")
            lines.append(f"Failed approaches ({len(failed)} -- do not retry identically):")
            for entry in failed[:5]:
                lines.append(f"  - {entry.get('tool')}: {str(entry.get('cause', ''))[:120]}")
        if summary.get("next_action"):
            lines.append("")
            lines.append(f"Next action: {summary['next_action']}")
        rendered = "\n".join(lines)

    out_path = getattr(args, "out", None)
    if out_path:
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


def cmd_proof(args: argparse.Namespace) -> int:
    """Build or verify a redacted completion receipt from trusted evidence."""
    try:
        from gravitas_proof import main as proof_main
    except ModuleNotFoundError:
        print(json.dumps({"error": f"runtime assets not found under {ROOT}"}))
        return 1
    return proof_main(args)


def _legacy_validator_argv(command: str) -> tuple[list[str] | None, str | None]:
    """Convert a shell-free legacy validator command to direct argv safely."""
    if not command.strip():
        return None, "command is empty"
    if any(char in command for char in ("$", "`", "*", "?", "[", "]", "{", "}", "~", "#", "\\", "\n", "\r")):
        return None, "command uses shell expansion, escaping, or multiline syntax; convert it manually"
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>();")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        argv = list(lexer)
    except ValueError as error:
        return None, f"command quoting is invalid: {error}"
    if not argv:
        return None, "command is empty"
    shell_punctuation = ";&|<>()"
    if any(token and all(char in shell_punctuation for char in token) for token in argv):
        return None, "command uses shell operators or grouping; convert it manually"
    if argv[0].split("=", 1)[0].isidentifier() and "=" in argv[0]:
        return None, "command uses a shell environment assignment; convert it manually"
    return argv, None


def cmd_migrate(args: argparse.Namespace) -> int:
    """Migrate legacy session contracts in place and report manual cases."""
    try:
        from gravitas_policy import MODE_ALIASES, MODES
    except ModuleNotFoundError:
        print(json.dumps({"error": f"runtime assets not found under {ROOT}"}))
        return 1
    root = Path(args.root)
    session_base = root / ".gravitas" / "sessions"
    migrated, issues = [], []
    if session_base.is_dir():
        for contract_path in sorted(session_base.glob("*/contract.json")):
            try:
                contract = json.loads(contract_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                issues.append({"contract": str(contract_path), "issue": f"unreadable: {error}"})
                continue
            if not isinstance(contract, dict):
                issues.append({"contract": str(contract_path), "issue": "not an object"})
                continue
            changes = []
            changed = False
            mode = contract.get("mode")
            if isinstance(mode, str) and mode in MODE_ALIASES:
                contract["mode"] = MODE_ALIASES[mode]
                changes.append({"mode": f"{mode} -> {contract['mode']}"})
                changed = True
            elif not isinstance(mode, str) or mode not in MODES:
                issues.append({"contract": str(contract_path), "issue": f"unknown mode: {mode!r}"})

            validators = contract.get("validators", [])
            if not isinstance(validators, list):
                issues.append({"contract": str(contract_path), "issue": "validators must be an array"})
            else:
                for index, validator in enumerate(validators):
                    if not isinstance(validator, dict):
                        issues.append({"contract": str(contract_path),
                                       "issue": f"validator at index {index} is not an object"})
                        continue
                    command = validator.get("command")
                    if isinstance(command, str):
                        argv, error = _legacy_validator_argv(command)
                        if error:
                            label = validator.get("id", f"index {index}")
                            issues.append({"contract": str(contract_path),
                                           "issue": f"validator {label!r}: {error}"})
                            continue
                        validator["command"] = argv
                        label = validator.get("id", f"index {index}")
                        changes.append({"validator_command": f"{label}: string -> argv"})
                        changed = True
                    elif (not isinstance(command, list) or not command
                          or not all(isinstance(part, str) for part in command)):
                        label = validator.get("id", f"index {index}")
                        issues.append({"contract": str(contract_path),
                                       "issue": f"validator {label!r}: command must be a non-empty argv array"})
            if not contract.get("acceptance_criteria"):
                issues.append({"contract": str(contract_path), "issue": "no acceptance criteria"})
            if changed:
                contract_path.write_text(json.dumps(contract, indent=2) + "\n", encoding="utf-8")
                migrated.append({"contract": str(contract_path), "changes": changes})
    result = {"ok": True, "migrated": migrated, "issues": issues}
    print(json.dumps(result, indent=2))
    return 0


def _stable_release_version(value: str) -> tuple[int, int, int] | None:
    """Parse a stable X.Y.Z version or vX.Y.Z GitHub release tag."""
    normalized = value.removeprefix("v")
    parts = normalized.split(".")
    if len(parts) != 3 or any(not part.isdecimal() for part in parts):
        return None
    return (int(parts[0]), int(parts[1]), int(parts[2]))


def cmd_update(args: argparse.Namespace) -> int:
    """Report the installed version and latest stable GRAVITAS GitHub release."""
    try:
        from importlib.metadata import version as package_version
        installed = package_version("gravitas-agent-runtime")
    except Exception:  # noqa: BLE001 -- metadata may be absent in checkouts
        installed = "checkout"
    if not args.check:
        print(json.dumps({
            "installed": installed,
            "hint": "See docs/install.md for host updates; --check reads this repository's latest stable GitHub Release.",
        }))
        return 0

    import urllib.error
    import urllib.request

    release_url = "https://api.github.com/repos/udaysharmadev/Gravitas/releases/latest"
    try:
        with urllib.request.urlopen(release_url, timeout=10) as response:
            release = json.loads(response.read())
    except urllib.error.HTTPError as error:
        if error.code == 404:
            print(json.dumps({
                "installed": installed,
                "latest": None,
                "update_available": False,
                "reason": "No stable GitHub Release has been published.",
            }))
        else:
            print(json.dumps({
                "installed": installed,
                "latest": "unknown",
                "update_available": None,
                "reason": f"offline or unreachable: {error}",
            }))
        return 0
    except Exception as error:  # noqa: BLE001 -- offline is an expected state
        print(json.dumps({
            "installed": installed,
            "latest": "unknown",
            "update_available": None,
            "reason": f"offline or unreachable: {error}",
        }))
        return 0

    if not isinstance(release, dict):
        print(json.dumps({
            "installed": installed,
            "latest": "unknown",
            "update_available": None,
            "reason": "GitHub's latest-release response is not a JSON object.",
        }))
        return 0

    tag = release.get("tag_name")
    if not isinstance(tag, str) or not tag:
        print(json.dumps({
            "installed": installed,
            "latest": "unknown",
            "update_available": None,
            "reason": "GitHub's latest-release response has no tag_name.",
        }))
        return 0

    latest = tag.removeprefix("v")
    installed_key = _stable_release_version(installed)
    latest_key = _stable_release_version(tag)
    update_available = None
    reason = None
    if installed_key is None or latest_key is None:
        reason = "A stable X.Y.Z version could not be determined."
    else:
        update_available = latest_key > installed_key

    result = {
        "installed": installed,
        "latest": latest,
        "update_available": update_available,
    }
    if reason:
        result["reason"] = reason
    print(json.dumps(result))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="gravitas")
    sub = parser.add_subparsers(dest="subcommand", required=True)
    doctor = sub.add_parser("doctor", help="Check runtime assets, host versions, installed components, and capabilities")
    doctor.add_argument("--root", default=".", help="Project root to inspect (default: current directory)")
    doctor.set_defaults(func=cmd_doctor)
    status = sub.add_parser("status", help="List Gravitas sessions in a workspace")
    status.add_argument("--root", default=".", help="Workspace root directory (default: current directory)")
    status.add_argument("--table", action="store_true", help="Render a human-readable summary table instead of JSON")
    status.set_defaults(func=cmd_status)
    verify = sub.add_parser("verify"); verify.add_argument("--session-dir", required=True); verify.add_argument("--backfill-anchors", action="store_true", help="anchor the current head of a pre-existing ledger, then verify"); verify.set_defaults(func=cmd_verify)
    gc = sub.add_parser("gc"); gc.add_argument("--older-than-days", type=int, default=30); gc.add_argument("--apply", action="store_true", help="delete instead of reporting"); gc.set_defaults(func=cmd_gc)
    cancel_children = sub.add_parser("cancel-children", help="Revoke child-session authority for a parent session")
    cancel_children.add_argument("--session-dir", required=True, help="Parent session directory under this workspace's .gravitas/sessions")
    cancel_children.add_argument("--child-key", help="Cancel only this child registration (raw conversation ID, key, or pending key)")
    cancel_children.add_argument("--reason", default="parent cancelled delegated work")
    cancel_children.add_argument("--if-active", action="store_true", help="Succeed without changes if the targeted child is already terminal")
    cancel_children.set_defaults(func=cmd_cancel_children)
    reconcile_children = sub.add_parser("reconcile-children", help="Inspect or reconcile orphaned child-session registrations")
    reconcile_children.add_argument("--session-dir", required=True, help="Parent session directory under this workspace's .gravitas/sessions")
    reconcile_selector = reconcile_children.add_mutually_exclusive_group()
    reconcile_selector.add_argument("--child-key", help="Reconcile only this child registration (raw conversation ID, key, or pending key)")
    reconcile_selector.add_argument("--active-id", action="append", default=None, help="Conversation ID or key reported active by the host (repeatable)")
    reconcile_selector.add_argument("--no-active", action="store_true", help="Explicitly declare that the host reports zero active subagents")
    reconcile_children.add_argument("--reason", default="orphaned child session reconciled")
    reconcile_children.add_argument("--dry-run", action="store_true", help="Report child states and planned reconciliations without modifying state")
    reconcile_children.set_defaults(func=cmd_reconcile_children)
    formalize = sub.add_parser(
        "formalize",
        help="Validate and promote a provisional root session to a formal task contract",
    )
    formalize_target = formalize.add_mutually_exclusive_group(required=True)
    formalize_target.add_argument("--conversation-id", help="Antigravity conversation ID for the root session")
    formalize_target.add_argument("--session-dir", help="Session directory under this workspace's .gravitas/sessions")
    formalize_target.add_argument("--task-id", help="Task ID for a named session")
    formalize_contract = formalize.add_mutually_exclusive_group(required=True)
    formalize_contract.add_argument("--contract", help="Path to formal task contract JSON file")
    formalize_contract.add_argument("--contract-json", help="Formal task contract as inline JSON string")
    formalize.add_argument("--workspace", help="Explicit workspace root containing .gravitas/sessions")
    formalize.add_argument("--create", action="store_true", help="Allow creating a new session directory if absent")
    formalize.add_argument("--replace", action="store_true", help="Allow replacing an already-formalized contract with a different one")
    formalize.set_defaults(func=cmd_formalize)
    job_parser = sub.add_parser("job", help="Inspect Windows Job Objects and manage supervised long-running jobs")
    job_sub = job_parser.add_subparsers(dest="job_action", required=True)
    job_probe = job_sub.add_parser("probe", help="Inspect current Windows Job Object limits")
    job_probe.set_defaults(func=cmd_job)
    job_start = job_sub.add_parser("start", help="Launch a supervised job with persistent logs and dedup guard")
    job_start.add_argument("--session-dir", required=True)
    job_start.add_argument("--cwd", default=".")
    job_start.add_argument("--job-key", default=None)
    job_start.add_argument("--timeout", type=int, default=3600)
    job_start.add_argument("--detach", action="store_true")
    job_start.add_argument("command", nargs=argparse.REMAINDER)
    job_start.set_defaults(func=cmd_job)
    job_status_p = job_sub.add_parser("status", help="Reconcile and report managed job status")
    job_status_p.add_argument("--session-dir", required=True)
    job_status_p.add_argument("--job-id", default=None)
    job_status_p.set_defaults(func=cmd_job)
    job_cancel = job_sub.add_parser("cancel", help="Cancel a managed job and its descendant tree")
    job_cancel.add_argument("--session-dir", required=True)
    job_cancel.add_argument("--job-id", required=True)
    job_cancel.add_argument("--reason", default="cancelled by user")
    job_cancel.set_defaults(func=cmd_job)
    validator = sub.add_parser("validator"); validator.add_argument("--native", action="store_true", help=argparse.SUPPRESS); validator.add_argument("--session-dir", required=True); validator.add_argument("--validator-id", required=True); validator.add_argument("--criterion-id", action="append", default=[]); validator.add_argument("command", nargs=argparse.REMAINDER); validator.set_defaults(func=cmd_validator)
    decide = sub.add_parser("decide", help="Emit a planning-policy record (planning, context/verification depth, delegation, reason codes) from --signals JSON")
    decide.add_argument("--signals", default="", help="JSON object of policy signals, e.g. '{\"dependent_files\": true, \"files\": 3}'")
    decide.add_argument("--root", default=".", help="Project root for optional context scouting")
    decide.add_argument("--changed", nargs="+", help="Changed paths to scout before selecting context depth")
    decide.add_argument("--symptom", default="", help="Failure text or symbol to rank during scouting")
    decide.add_argument("--budget-lines", type=int, default=400,
                        help="Hard source-line budget for optional scouting (default: 400)")
    decide.set_defaults(func=cmd_decide)
    summarize = sub.add_parser("summarize", help="Emit the durable compact session state for handoff or resume")
    summarize.add_argument("--session-dir", required=True)
    summarize.add_argument("--max-tokens", type=int, help="Optional estimated token budget; degrades history fields while keeping contract")
    summarize.set_defaults(func=cmd_summarize)
    disclose = sub.add_parser("disclose", help="Read a symbol, line range, or bounded chunk from a workspace file")
    disclose.add_argument("--root", default=".")
    disclose.add_argument("--path", required=True, help="Workspace-relative path to read")
    disclose.add_argument("--symbol", help="Python function or class symbol name to disclose first")
    disclose.add_argument("--start-line", type=int, help="1-based start line")
    disclose.add_argument("--end-line", type=int, help="1-based end line")
    disclose.add_argument("--chunk", type=int, default=1, help="1-based continuation chunk index")
    disclose.add_argument("--chunk-lines", type=int, default=60, help="Lines per chunk (default: 60)")
    disclose.add_argument("--continuation-token", help="Resume from a prior chunk or line-window continuation token")
    disclose.set_defaults(func=cmd_disclose)
    trace = sub.add_parser("trace-lint", help="Inspect session ledgers for bounded diagnostic patterns; never gates completion")
    trace.add_argument("--session-dir", required=True)
    trace.add_argument("--max-events", type=int, default=5_000, help="Maximum JSONL records read per ledger (1-50000)")
    trace.add_argument("--max-bytes", type=int, default=4_000_000, help="Maximum bytes read per ledger (1-16000000)")
    trace.add_argument("--max-tool-calls", type=int, default=50, help="Observed action threshold for excessive-call diagnostics (1-50000)")
    trace.set_defaults(func=cmd_trace_lint)
    context = sub.add_parser("context", help="Ranked repository context for changed files at a disclosure depth")
    context.add_argument("--root", default=".")
    context.add_argument("--changed", nargs="+", required=True)
    context.add_argument("--depth", default="dependency", choices=["target", "dependency", "subsystem"])
    context.add_argument("--session-dir", help="Session whose mandatory contract and recovery state are included")
    context.add_argument("--input-budget", type=int, help="Estimated input token budget; enables context compilation")
    context.add_argument("--output-budget", type=int, help="Requested output token budget (reported, not enforced by the host; default 1024)")
    context.add_argument("--instruction", action="append", default=[], help="Workspace instruction or skill file to retain (repeatable)")
    context.add_argument("--disclosure", action="store_true", help="Enable progressive disclosure for non-required context files and include compact task reminder")
    context.add_argument("--disclosure-lines", type=int, default=40, help="Lines per disclosed chunk when --disclosure is enabled (default: 40)")
    context.add_argument("--symptom", default="", help="Failure symptom or symbol used to rank and window disclosed files")
    context.set_defaults(func=cmd_context)
    scout = sub.add_parser("scout", help="Rank changed-file context with a hard source-line budget")
    scout.add_argument("--root", default=".")
    scout.add_argument("--changed", nargs="+", required=True)
    scout.add_argument("--symptom", default="")
    scout.add_argument("--budget-lines", type=int, default=400)
    scout.set_defaults(func=cmd_scout)
    validators = sub.add_parser("validators", help="Discover repo-aware validators and print an escalation plan")
    validators.add_argument("--root", default=".")
    validators.add_argument("--depth", default="targeted", choices=["targeted", "impact", "full"])
    validators.add_argument("--changed", nargs="*", default=[])
    validators.add_argument("--failure-evidence", action="store_true")
    validators.add_argument("--release", action="store_true")
    validators.set_defaults(func=cmd_validators)
    repro = sub.add_parser("repro", help="Run a bug reproducer bound to a criterion (reproduction-first protocol)")
    repro.add_argument("--session-dir", required=True)
    repro.add_argument("--criterion-id", required=True)
    repro.add_argument("--reproducer-id", help="Declared reproducer ID from the task contract")
    repro.add_argument("--phase", default="before", choices=["before", "after"])
    repro.add_argument("--hypothesis-id", help="Recovery hypothesis to bind this reproducer run to")
    repro.add_argument("--sample-id", help="Pending recovery patch sample for an after run")
    repro.add_argument("--unreproducible", action="store_true")
    repro.add_argument("--reason", default="")
    repro.add_argument("--cwd", default=".")
    repro.add_argument("command", nargs=argparse.REMAINDER)
    repro.set_defaults(func=cmd_repro)
    resolve = sub.add_parser("resolve-failure", help="Mark a failed fingerprint resolved so it can be retried")
    resolve.add_argument("--session-dir", required=True)
    resolve.add_argument("--fingerprint", required=True)
    resolve.add_argument("--reason", required=True)
    resolve.add_argument("--file", action="append", default=[],
                         help="Target file that must be re-read before completion (repeatable)")
    resolve.add_argument("--criterion-id", action="append", default=[],
                         help="Criterion requiring a fresh validator PASS (repeatable)")
    resolve.set_defaults(func=cmd_resolve_failure)
    recovery = sub.add_parser("recovery", help="Manage the bounded, evidence-linked failure-recovery loop")
    recovery.add_argument("--session-dir", required=True)
    recovery_commands = recovery.add_subparsers(dest="recovery_action", required=True)
    hypothesis = recovery_commands.add_parser("hypothesis", help="Start a diagnosis cycle with one discriminator")
    hypothesis.add_argument("--hypothesis-id", required=True)
    hypothesis.add_argument("--claim", required=True)
    hypothesis.add_argument("--discriminator", required=True, help="Why the declared reproducer distinguishes this hypothesis")
    hypothesis.add_argument("--criterion-id", required=True)
    hypothesis.add_argument("--reproducer-id", required=True)
    hypothesis.add_argument("--failure-class", required=True, choices=[
        "model_error", "wrong_context", "wrong_tool", "bad_hypothesis", "environment",
        "rate_limit", "flaky", "regression", "incomplete_requirements"])
    sample = recovery_commands.add_parser("sample", help="Begin one bounded patch sample")
    sample.add_argument("--hypothesis-id", required=True)
    classify = recovery_commands.add_parser("classify", help="Classify a failed patch sample and record its next action")
    classify.add_argument("--hypothesis-id", required=True)
    classify.add_argument("--sample-id", required=True)
    classify.add_argument("--failure-class", required=True, choices=[
        "model_error", "wrong_context", "wrong_tool", "bad_hypothesis", "environment",
        "rate_limit", "flaky", "regression", "incomplete_requirements"])
    recovery_commands.add_parser("status", help="Show loop counters, evidence, and the next bounded action")
    recovery.set_defaults(func=cmd_recovery)
    edge = sub.add_parser("edge-cases", help="Expand seed values into deterministic boundary variants")
    edge.add_argument("--seeds", default="[]", help="JSON array of seed values")
    edge.set_defaults(func=cmd_edge_cases)
    adv = sub.add_parser("adversarial-verify", help="Opt-in boundary/property checks in a disposable sandbox")
    adv.add_argument("--cwd", default=".", help="Workspace root containing target file")
    adv.add_argument("--target", required=True, help="Relative path to target Python file")
    adv.add_argument("--function", default="transform", help="Target function name")
    adv.add_argument("--property-kind", default="generic", help="Property family (generic, normalize, deduplicate, redact, clamp, slug)")
    adv.add_argument("--seeds", default="", help="Optional JSON array of seed values")
    adv.add_argument("--enable", action="store_true", help="Explicit opt-in flag (or set GRAVITAS_ADVERSARIAL_VERIFY=1)")
    adv.add_argument("--timeout", type=int, default=10, help="Wall-clock timeout in seconds")
    adv.add_argument("--output-cap", type=int, default=4000, help="Max captured stdout+stderr bytes")
    adv.set_defaults(func=cmd_adversarial_verify)
    guard = sub.add_parser("guard", help="Policy decision for a host envelope (used by the OpenCode plugin shim)")
    guard.add_argument("--envelope", default="", help="HostEnvelope JSON; reads stdin when empty")
    guard.add_argument("--contract", default="", help="Workspace contract JSON path (default: .gravitas/opencode-contract.json)")
    guard.set_defaults(func=cmd_guard)
    claude_hook = sub.add_parser("claude-hook", help="Handle a Claude Code tool hook")
    claude_hook.add_argument("--event", choices=["pre", "post"], required=True)
    claude_hook.set_defaults(func=cmd_claude_hook)
    init = sub.add_parser("init", help="Scaffold host configuration (auto-detects opencode/antigravity/claude-code markers)")
    init.add_argument("--host", default="auto", choices=["auto", "opencode", "antigravity", "claude-code"])
    init.add_argument("--profile", default="balanced", choices=["fast", "balanced", "strict"])
    init.add_argument("--root", default=".")
    init.set_defaults(func=cmd_init)
    explain = sub.add_parser("explain", help="Render a human-readable session explanation (state, evidence, next actions)")
    explain.add_argument("--session-dir", required=True)
    explain.add_argument("--out", help="Write the rendered explanation to this file path")
    explain_format = explain.add_mutually_exclusive_group()
    explain_format.add_argument("--json", action="store_true", help="Emit machine-readable summary instead of text")
    explain_format.add_argument("--markdown", action="store_true", help="Emit GitHub-flavored Markdown report instead of text")
    explain.set_defaults(func=cmd_explain)
    proof = sub.add_parser("proof", help="Build or verify a redacted, evidence-bound completion receipt")
    proof.add_argument("--session-dir", help="Session directory (defaults to the latest session in the current project)")
    proof.add_argument("--json", action="store_true", help="Emit the full machine-readable receipt")
    proof.add_argument("--output", help="Write the machine-readable receipt to this file")
    proof.add_argument("--verify", nargs="?", const="", help="Verify a saved receipt (default: .gravitas/proof.json)")
    proof.set_defaults(func=cmd_proof)
    migrate = sub.add_parser("migrate", help="Migrate legacy session contracts (mode aliases and safe validator argv)")
    migrate.add_argument("--root", default=".")
    migrate.set_defaults(func=cmd_migrate)
    update = sub.add_parser("update", help="Check for a newer GRAVITAS release (offline-tolerant)")
    update.add_argument("--check", action="store_true", help="Query this repository for its latest stable GitHub Release")
    update.set_defaults(func=cmd_update)
    for name in ("upgrade", "uninstall"):
        command = sub.add_parser(name, help=f"Plan {name} of managed project files")
        command.add_argument("--root", default=".")
        command.add_argument("--apply", action="store_true", help="Apply the displayed plan")
        command.set_defaults(func=cmd_manage)
    bench = sub.add_parser("bench", help="GravitasBench reproducibility CLI (doctor, build-corpus, pilot, run, report)")
    bench.add_argument("bench_args", nargs=argparse.REMAINDER)
    bench.set_defaults(func=cmd_bench)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
