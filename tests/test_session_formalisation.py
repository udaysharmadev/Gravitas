"""Permanent regression tests for provisional session formalisation, workspace isolation, and delegation.

Covers:
- Session lifecycle: provisional start, valid formalize, invalid/missing contract rejection,
  repeated identical formalize (idempotent no-op preserving formalized_at), repeated different
  formalize (rejected unless --replace), extra state preservation, restart persistence.
- Delegation: provisional blocked, formalised authorised allowed, forbidden/invalid policy blocked,
  corrupt/missing contract blocked, child receives exact restricted scope & cannot escalate,
  delegation_policy='required' cannot be satisfied by self-review.
- Path & isolation: unrelated project workspace (wrong cwd never creates phantom session!),
  paths containing spaces, absolute & relative paths, missing directories, invalid traversal
  paths, explicit --workspace targeting, existing session preservation, concurrent bootstrap.
- Recovery: formalize succeeds -> delegation succeeds; formalize fails -> delegation remains
  blocked; actionable absolute diagnostic; retrying does not duplicate child sessions.
- End-to-end 10-step acceptance scenario in a workspace path with spaces.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import init_session
import session_start
from session_context import conversation_key


def _env(home_root: Path) -> dict[str, str]:
    env = os.environ.copy()
    home = str(home_root / ".test-home")
    env["HOME"] = home
    if os.name == "nt":
        env["USERPROFILE"] = home
    return env


def _run_hook(script: str, payload: dict | None, *, cwd: Path, home_root: Path, args: tuple[str, ...] = ()) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        input=json.dumps(payload) if payload is not None else None,
        text=True,
        capture_output=True,
        cwd=cwd,
        env=_env(home_root),
        timeout=20.0,
        check=False,
    )


def _run_cli(*args: str, cwd: Path, home_root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "gravitas_cli.py"), *args],
        text=True,
        capture_output=True,
        cwd=cwd,
        env=_env(home_root),
        timeout=20.0,
        check=False,
    )


def _contract(workspace: Path, **overrides) -> dict:
    base = {
        "mode": "implement",
        "objective": "Formalisation regression task",
        "allowed_write_scope": [str(workspace.resolve())],
        "acceptance_criteria": [
            {"id": "AC1", "statement": "Delegated review verified", "validators": ["unit"]},
        ],
        "validators": [
            {"id": "unit", "command": [sys.executable, "-c", "pass"], "criterion_ids": ["AC1"]},
        ],
        "required_validators": ["unit"],
        "delegation_policy": "allowed",
        "budget": "balanced",
    }
    base.update(overrides)
    return base


class SessionFormalisationTests(unittest.TestCase):
    def _bootstrap(self, workspace: Path, conv_id: str, *, home_root: Path) -> tuple[dict, Path, dict]:
        payload = {
            "conversationId": conv_id,
            "workspacePaths": [str(workspace)],
            "lastUserInput": "Start formalisation test",
        }
        res = _run_hook("session_start.py", payload, cwd=workspace, home_root=home_root)
        self.assertEqual(res.returncode, 0, res.stderr)
        key = conversation_key(payload)
        assert key is not None
        return payload, workspace / ".gravitas" / "sessions" / key, json.loads(res.stdout)

    def test_wrong_cwd_refuses_phantom_session_and_workspace_flag_works_with_spaces(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project_ws = root / "unrelated project with spaces"
            other_repo = root / "gravitas repo copy"
            project_ws.mkdir()
            other_repo.mkdir()
            payload, session_dir, start_json = self._bootstrap(project_ws, "space-conv", home_root=root)

            # Hook diagnostic uses absolute --workspace and --session-dir paths.
            notice = start_json["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn(f'--workspace "{project_ws.resolve()}"', notice)
            self.assertIn(f'--session-dir "{session_dir.resolve()}"', notice)

            spawn = json.loads(_run_hook(
                "pre_tool.py",
                {**payload, "toolCall": {"name": "invoke_subagent", "args": {"Role": "research", "Prompt": "Audit"}}},
                cwd=project_ws, home_root=root,
            ).stdout)
            self.assertEqual(spawn["decision"], "deny", spawn)
            self.assertIn(f'--workspace "{project_ws.resolve()}"', spawn["reason"])
            self.assertIn(f'--session-dir "{session_dir.resolve()}"', spawn["reason"])

            # Contract file in a path with spaces.
            cfile = project_ws / "contracts dir" / "formal contract.json"
            cfile.parent.mkdir()
            cfile.write_text(json.dumps(_contract(project_ws)), encoding="utf-8")

            # 1) Relative session_dir run from WRONG cwd MUST fail and NOT create phantom session in other_repo!
            rel_session = str(session_dir.relative_to(project_ws))
            wrong_rel = _run_cli(
                "formalize", "--session-dir", rel_session, "--contract", str(cfile),
                cwd=other_repo, home_root=root,
            )
            self.assertNotEqual(wrong_rel.returncode, 0)
            self.assertFalse((other_repo / ".gravitas" / "sessions" / session_dir.name).exists())

            # 2) Absolute session_dir run from WRONG cwd without --workspace MUST fail with explicit --workspace hint!
            wrong_abs = _run_cli(
                "formalize", "--session-dir", str(session_dir), "--contract", str(cfile),
                cwd=other_repo, home_root=root,
            )
            self.assertNotEqual(wrong_abs.returncode, 0)
            self.assertIn(str(project_ws.resolve()), json.loads(wrong_abs.stdout)["error"])
            self.assertFalse((other_repo / ".gravitas").exists())

            # 3) Explicit --workspace succeeds even when cwd is other_repo, writing ONLY inside project_ws!
            ok = _run_cli(
                "formalize", "--workspace", str(project_ws), "--session-dir", rel_session,
                "--contract", str(cfile), cwd=other_repo, home_root=root,
            )
            self.assertEqual(ok.returncode, 0, ok.stderr or ok.stdout)
            out = json.loads(ok.stdout)
            self.assertFalse(out["provisional"])
            self.assertTrue(out["changed"])
            self.assertFalse(out["already_formalized"])
            self.assertFalse((other_repo / ".gravitas").exists())
            self.assertNotIn("provisional", json.loads((session_dir / "contract.json").read_text(encoding="utf-8")))

    def test_repeated_formalisation_idempotency_replace_and_extra_state_preservation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "ws"
            ws.mkdir()
            _, session_dir, _ = self._bootstrap(ws, "idem-conv", home_root=root)

            # Seed extra state field that must survive formalisation.
            state_path = session_dir / "state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state["verification_targets"] = ["target_a.py"]
            state["custom_note"] = "preserve-me"
            state_path.write_text(json.dumps(state), encoding="utf-8")

            c1 = _contract(ws, objective="Version 1")
            cfile = ws / "c.json"
            cfile.write_text(json.dumps(c1), encoding="utf-8")
            first = json.loads(_run_cli(
                "formalize", "--workspace", str(ws), "--session-dir", str(session_dir),
                "--contract", str(cfile), cwd=ws, home_root=root,
            ).stdout)
            self.assertTrue(first["changed"])
            state_after_1 = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state_after_1["verification_targets"], ["target_a.py"])
            self.assertEqual(state_after_1["custom_note"], "preserve-me")
            formalized_at_1 = state_after_1["formalized_at"]

            # Repeated identical formalisation is a clean idempotent no-op.
            second = json.loads(_run_cli(
                "formalize", "--workspace", str(ws), "--session-dir", str(session_dir),
                "--contract", str(cfile), cwd=ws, home_root=root,
            ).stdout)
            self.assertTrue(second["already_formalized"])
            self.assertFalse(second["changed"])
            state_after_2 = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state_after_2["formalized_at"], formalized_at_1)

            # Different contract rejected without --replace; allowed with --replace.
            c2 = _contract(ws, objective="Version 2")
            cfile.write_text(json.dumps(c2), encoding="utf-8")
            rejected = _run_cli(
                "formalize", "--workspace", str(ws), "--session-dir", str(session_dir),
                "--contract", str(cfile), cwd=ws, home_root=root,
            )
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("--replace", rejected.stdout)
            self.assertEqual(json.loads((session_dir / "contract.json").read_text(encoding="utf-8"))["objective"], "Version 1")

            replaced = _run_cli(
                "formalize", "--workspace", str(ws), "--session-dir", str(session_dir),
                "--contract", str(cfile), "--replace", cwd=ws, home_root=root,
            )
            self.assertEqual(replaced.returncode, 0, replaced.stderr or replaced.stdout)
            self.assertEqual(json.loads((session_dir / "contract.json").read_text(encoding="utf-8"))["objective"], "Version 2")

    def test_corrupt_missing_and_invalid_contracts_fail_closed_and_paths_validated(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "ws"
            ws.mkdir()
            payload, session_dir, _ = self._bootstrap(ws, "bad-conv", home_root=root)

            # Missing contract file rejected without mutating provisional session.
            missing = _run_cli(
                "formalize", "--workspace", str(ws), "--session-dir", str(session_dir),
                "--contract", str(ws / "does-not-exist.json"), cwd=ws, home_root=root,
            )
            self.assertNotEqual(missing.returncode, 0)
            self.assertTrue(json.loads((session_dir / "contract.json").read_text(encoding="utf-8"))["provisional"])

            # Invalid contract JSON rejected before mutation; delegation remains blocked.
            bad_file = ws / "bad.json"
            bad_file.write_text(json.dumps(_contract(ws, acceptance_criteria=[])), encoding="utf-8")
            bad = _run_cli(
                "formalize", "--workspace", str(ws), "--session-dir", str(session_dir),
                "--contract", str(bad_file), cwd=ws, home_root=root,
            )
            self.assertNotEqual(bad.returncode, 0)
            denied = json.loads(_run_hook(
                "pre_tool.py",
                {**payload, "toolCall": {"name": "invoke_subagent", "args": {"Role": "research", "Prompt": "x"}}},
                cwd=ws, home_root=root,
            ).stdout)
            self.assertEqual(denied["decision"], "deny", denied)

            # Corrupt contract.json on disk fails closed cleanly in pre_tool.py.
            (session_dir / "contract.json").write_text("{corrupt", encoding="utf-8")
            corrupt_deny = json.loads(_run_hook(
                "pre_tool.py",
                {**payload, "toolCall": {"name": "invoke_subagent", "args": {"Role": "research", "Prompt": "x"}}},
                cwd=ws, home_root=root,
            ).stdout)
            self.assertEqual(corrupt_deny["decision"], "deny", corrupt_deny)
            self.assertIn("corrupt", corrupt_deny["reason"].lower())

            # Traversal and missing workspace rejected cleanly by resolve_formalize_target.
            with self.assertRaises(ValueError):
                init_session.resolve_formalize_target(workspace=ws, session_dir="..", create=False)
            with self.assertRaises(ValueError):
                init_session.resolve_formalize_target(workspace=ws / "missing", conversation_id="x", create=False)

    def test_concurrent_bootstrap_root_session_is_serialized_and_consistent(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            payload = {
                "conversationId": "concurrent-boot",
                "workspacePaths": [str(ws)],
                "lastUserInput": "Concurrent start",
            }
            old_cwd = Path.cwd()
            os.chdir(ws)
            try:
                def run_boot(_):
                    session_start.bootstrap_root_session(payload)
                with ThreadPoolExecutor(max_workers=8) as pool:
                    list(pool.map(run_boot, range(8)))
            finally:
                os.chdir(old_cwd)
            key = conversation_key(payload)
            assert key is not None
            session_dir = ws / ".gravitas" / "sessions" / key
            contract = json.loads((session_dir / "contract.json").read_text(encoding="utf-8"))
            state = json.loads((session_dir / "state.json").read_text(encoding="utf-8"))
            self.assertTrue(contract["provisional"])
            self.assertEqual(state["session_key"], key)

    def test_end_to_end_10_step_acceptance_scenario_in_spaced_workspace(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project_ws = root / "ordinary project app"
            project_ws.mkdir()
            # 1-2. Start fresh root session & confirm provisional state.
            root_payload, root_dir, _ = self._bootstrap(project_ws, "accept-root", home_root=root)
            self.assertTrue(json.loads((root_dir / "contract.json").read_text(encoding="utf-8"))["provisional"])

            # Delegation BEFORE formalisation is safely rejected.
            pre_deny = json.loads(_run_hook(
                "pre_tool.py",
                {**root_payload, "toolCall": {"name": "invoke_subagent", "args": {"Role": "research", "Prompt": "Review"}}},
                cwd=project_ws, home_root=root,
            ).stdout)
            self.assertEqual(pre_deny["decision"], "deny", pre_deny)

            # 3-4. Define valid formal contract & formalise root session.
            cfile = project_ws / "task contract.json"
            cfile.write_text(json.dumps(_contract(project_ws, delegation_policy="required")), encoding="utf-8")
            form = _run_cli(
                "formalize", "--workspace", str(project_ws), "--session-dir", str(root_dir),
                "--contract", str(cfile), cwd=project_ws, home_root=root,
            )
            self.assertEqual(form.returncode, 0, form.stderr or form.stdout)

            # 5. Verify session is formalised.
            root_contract = json.loads((root_dir / "contract.json").read_text(encoding="utf-8"))
            self.assertNotIn("provisional", root_contract)
            self.assertEqual(root_contract["delegation_policy"], "required")

            # 6. Delegate read-only review task to a separate Carbon child session.
            spawn = json.loads(_run_hook(
                "pre_tool.py",
                {**root_payload, "toolCall": {"name": "invoke_subagent", "args": {
                    "TypeName": "research",
                    "Role": "Carbon Technical Reviewer",
                    "Model": "Gemini Carbon (High)",
                    "ReadOnly": True,
                    "Prompt": "Perform read-only technical review.",
                }}},
                cwd=project_ws, home_root=root,
            ).stdout)
            self.assertEqual(spawn["decision"], "allow", spawn)
            child_prompt = spawn["overwrite"]["Prompt"]
            self.assertIn("[GRAVITAS-CHILD:", child_prompt)

            # 7. Verify child starts with restricted scope & permissions.
            child_payload = {"conversationId": "accept-carbon-child", "workspacePaths": [str(project_ws)], "lastUserInput": child_prompt}
            _run_hook("session_start.py", child_payload, cwd=project_ws, home_root=root)
            child_key = conversation_key(child_payload)
            assert child_key is not None
            child_dir = project_ws / ".gravitas" / "sessions" / child_key
            child_contract = json.loads((child_dir / "contract.json").read_text(encoding="utf-8"))
            self.assertEqual(child_contract["parent_session"], root_dir.name)
            self.assertEqual(child_contract["mode"], "research")
            self.assertEqual(child_contract["allowed_write_scope"], [])
            self.assertTrue(child_contract["advisory"])
            # Child cannot write files or self-formalise to escalate.
            write_deny = json.loads(_run_hook(
                "pre_tool.py",
                {**child_payload, "stepIdx": 1, "toolCall": {"name": "write_to_file", "args": {"TargetFile": str(project_ws / "x.py"), "CodeContent": "1"}}},
                cwd=project_ws, home_root=root,
            ).stdout)
            self.assertEqual(write_deny["decision"], "deny", write_deny)
            esc = _run_cli(
                "formalize", "--workspace", str(project_ws), "--session-dir", str(child_dir),
                "--contract", str(cfile), cwd=project_ws, home_root=root,
            )
            self.assertNotEqual(esc.returncode, 0)

            # 8-9. Child completes & root records delegation + completion accurately.
            child_stop = json.loads(_run_hook("stop_gate.py", {**child_payload, "fullyIdle": True}, cwd=project_ws, home_root=root).stdout)
            self.assertEqual(child_stop["decision"], "allow", child_stop)
            root_state = json.loads((root_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(len(root_state["child_sessions"]), 1)
            self.assertEqual(root_state["child_sessions"][0]["key"], child_key)
            self.assertEqual(root_state["child_sessions"][0]["status"], "complete")

            # 10. Confirm all session files live in intended workspace.
            self.assertTrue((root_dir / "contract.json").is_file())
            self.assertTrue((child_dir / "contract.json").is_file())
            self.assertEqual(root_dir.parent.resolve(), (project_ws / ".gravitas" / "sessions").resolve())
            self.assertEqual(child_dir.parent.resolve(), (project_ws / ".gravitas" / "sessions").resolve())

    def test_security_hardening_corrupt_empty_advisory_task_id_and_cli_parity(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "sec ws"
            ws.mkdir()
            payload, session_dir, _ = self._bootstrap(ws, "sec-conv", home_root=root)

            # (a) Corrupt contract.json fails closed for mutating tools too (write_to_file, run_command).
            orig_contract = (session_dir / "contract.json").read_text(encoding="utf-8")
            (session_dir / "contract.json").write_text("{corrupt", encoding="utf-8")
            for tool, args in (
                ("write_to_file", {"TargetFile": str(ws / "new.py"), "CodeContent": "1"}),
                ("run_command", {"CommandLine": "python -c pass"}),
            ):
                dec = json.loads(_run_hook(
                    "pre_tool.py",
                    {**payload, "stepIdx": 1, "toolCall": {"name": tool, "args": args}},
                    cwd=ws, home_root=root,
                ).stdout)
                self.assertEqual(dec["decision"], "deny", (tool, dec))
                self.assertIn("corrupt", dec["reason"].lower())

            # (b) Empty {} contract.json blocks invoke_subagent.
            (session_dir / "contract.json").write_text("{}", encoding="utf-8")
            empty_dec = json.loads(_run_hook(
                "pre_tool.py",
                {**payload, "toolCall": {"name": "invoke_subagent", "args": {"Role": "research", "Prompt": "Hi"}}},
                cwd=ws, home_root=root,
            ).stdout)
            self.assertEqual(empty_dec["decision"], "deny", empty_dec)

            # (c) Non-object [] contract.json and state.json fail closed in formalize.
            (session_dir / "contract.json").write_text("[]", encoding="utf-8")
            cfile = ws / "formal.json"
            cfile.write_text(json.dumps(_contract(ws, task_id="explicit-task-1")), encoding="utf-8")
            bad_c = _run_cli("formalize", "--workspace", str(ws), "--session-dir", str(session_dir), "--contract", str(cfile), cwd=ws, home_root=root)
            self.assertNotEqual(bad_c.returncode, 0)
            (session_dir / "contract.json").write_text(orig_contract, encoding="utf-8")
            orig_state = (session_dir / "state.json").read_text(encoding="utf-8")
            (session_dir / "state.json").write_text("[]", encoding="utf-8")
            bad_s = _run_cli("formalize", "--workspace", str(ws), "--session-dir", str(session_dir), "--contract", str(cfile), cwd=ws, home_root=root)
            self.assertNotEqual(bad_s.returncode, 0)
            (session_dir / "state.json").write_text(orig_state, encoding="utf-8")

            # (d) Formal contract with advisory=true, parent_session, or delegation_policy=null rejected.
            for bad_fields in (
                {"advisory": True},
                {"advisory": "yes"},
                {"parent_session": "fake-parent"},
                {"delegation_policy": None},
                {"required_validators": "unit"},
            ):
                bad_file = ws / "bad_sec.json"
                bad_file.write_text(json.dumps(_contract(ws, **bad_fields)), encoding="utf-8")
                res = _run_cli("formalize", "--workspace", str(ws), "--session-dir", str(session_dir), "--contract", str(bad_file), cwd=ws, home_root=root)
                self.assertNotEqual(res.returncode, 0, bad_fields)

            # (e) Read-only formal contract rejects explicit null allowed_write_scope.
            ro_null = ws / "ro_null.json"
            ro_null.write_text(json.dumps(_contract(ws, mode="research", allowed_write_scope=None)), encoding="utf-8")
            ro_res = _run_cli("formalize", "--workspace", str(ws), "--session-dir", str(session_dir), "--contract", str(ro_null), cwd=ws, home_root=root)
            self.assertNotEqual(ro_res.returncode, 0)

            # (f) Evidence/failures ledgers preserved & contract task_id honored (not shadowed by conversation-<hash>).
            (session_dir / "evidence.jsonl").write_text('{"source":"read","file":"keep.py"}\n', encoding="utf-8")
            (session_dir / "failures.jsonl").write_text('{"tool":"read","error":"old"}\n', encoding="utf-8")
            # init_session.py --formalize enforces mutually exclusive flags.
            dup_target = _run_hook(
                "init_session.py", None, cwd=ws, home_root=root,
                args=("--formalize", "--workspace", str(ws), "--session-dir", str(session_dir), "--conversation-id", "x", "--contract", str(cfile)),
            )
            self.assertNotEqual(dup_target.returncode, 0)
            ok_init = _run_hook(
                "init_session.py", None, cwd=ws, home_root=root,
                args=("--formalize", "--workspace", str(ws), "--session-dir", str(session_dir), "--contract", str(cfile)),
            )
            self.assertEqual(ok_init.returncode, 0, ok_init.stderr or ok_init.stdout)
            new_state = json.loads((session_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(new_state["task_id"], "explicit-task-1")
            self.assertIn("keep.py", (session_dir / "evidence.jsonl").read_text(encoding="utf-8"))
            self.assertIn("old", (session_dir / "failures.jsonl").read_text(encoding="utf-8"))

            # (g) Restarting session_start.py does NOT revert formalised contract to provisional.
            restart = _run_hook("session_start.py", payload, cwd=ws, home_root=root)
            self.assertEqual(json.loads(restart.stdout), {})
            self.assertNotIn("provisional", json.loads((session_dir / "contract.json").read_text(encoding="utf-8")))

            # (h) --create succeeds for a brand-new formal session dir; invalid contract leaves no dir behind.
            new_bad_target = ws / ".gravitas" / "sessions" / "never-created"
            bad_create = _run_cli(
                "formalize", "--workspace", str(ws), "--session-dir", str(new_bad_target),
                "--create", "--contract", str(ws / "bad_sec.json"), cwd=ws, home_root=root,
            )
            self.assertNotEqual(bad_create.returncode, 0)
            self.assertFalse(new_bad_target.exists())
            good_target = ws / ".gravitas" / "sessions" / "created-formal"
            good_create = _run_cli(
                "formalize", "--workspace", str(ws), "--session-dir", str(good_target),
                "--create", "--contract", str(cfile), cwd=ws, home_root=root,
            )
            self.assertEqual(good_create.returncode, 0, good_create.stderr or good_create.stdout)
            self.assertTrue((good_target / "contract.json").is_file())

            # (i) Missing/uninitialized contract.json with GRAVITAS_STRICT_UNINITIALIZED=1 denies invoke_subagent with --create hint.
            strict_env = {**_env(root), "GRAVITAS_STRICT_UNINITIALIZED": "1"}
            uninit = subprocess.run(
                [sys.executable, str(SCRIPTS / "pre_tool.py")],
                input=json.dumps({
                    "conversationId": "never-init",
                    "workspacePaths": [str(ws)],
                    "toolCall": {"name": "invoke_subagent", "args": {"Role": "research", "Prompt": "x"}},
                }),
                text=True, capture_output=True, cwd=ws, env=strict_env, timeout=20.0, check=False,
            )
            uninit_dec = json.loads(uninit.stdout)
            self.assertEqual(uninit_dec["decision"], "deny", uninit_dec)
            self.assertIn("--create", uninit_dec["reason"])

            # (j) delegation_policy='forbidden' and invalid policy (including explicit null) fail closed in hooks.
            saved_contract = json.loads((session_dir / "contract.json").read_text(encoding="utf-8"))
            for bad_policy, expect_hook in (("forbidden", "pre_only"), ("bogus", "both"), (None, "both")):
                mut = {**saved_contract, "delegation_policy": bad_policy}
                (session_dir / "contract.json").write_text(json.dumps(mut), encoding="utf-8")
                pre_dec = json.loads(_run_hook(
                    "pre_tool.py",
                    {**payload, "toolCall": {"name": "invoke_subagent", "args": {"Role": "research", "Prompt": "x"}}},
                    cwd=ws, home_root=root,
                ).stdout)
                self.assertEqual(pre_dec["decision"], "deny", (bad_policy, pre_dec))
                if expect_hook == "both":
                    stop_dec = json.loads(_run_hook(
                        "stop_gate.py", {**payload, "fullyIdle": True}, cwd=ws, home_root=root,
                    ).stdout)
                    self.assertEqual(stop_dec["decision"], "continue", (bad_policy, stop_dec))
                    self.assertIn("invalid delegation_policy", stop_dec["reason"])
            (session_dir / "contract.json").write_text(json.dumps(saved_contract), encoding="utf-8")

            # (k) delegation_policy='required' blocks root stop_gate before verified child handoff and allows after.
            # Clear prior continue cycles from (j) and dummy failure from (f) so stop_after
            # proves genuine verified completion instead of hitting the circuit breaker.
            (session_dir / "stop_gate.log").unlink(missing_ok=True)
            (session_dir / "failures.jsonl").write_text("", encoding="utf-8")
            req_contract = {**saved_contract, "delegation_policy": "required"}
            (session_dir / "contract.json").write_text(json.dumps(req_contract), encoding="utf-8")
            val_res = _run_hook(
                "validator_runner.py", None, cwd=ws, home_root=root,
                args=("--session-dir", str(session_dir), "--validator-id", "unit", "--criterion-id", "AC1",
                      "--", sys.executable, "-c", "pass"),
            )
            self.assertEqual(val_res.returncode, 0, val_res.stderr or val_res.stdout)
            stop_before = json.loads(_run_hook(
                "stop_gate.py", {**payload, "fullyIdle": True}, cwd=ws, home_root=root,
            ).stdout)
            self.assertEqual(stop_before["decision"], "continue", stop_before)
            self.assertIn("delegation_policy='required'", stop_before["reason"])
            spawn_req = json.loads(_run_hook(
                "pre_tool.py",
                {**payload, "toolCall": {"name": "invoke_subagent", "args": {"Role": "research", "ReadOnly": True, "Prompt": "Verify"}}},
                cwd=ws, home_root=root,
            ).stdout)
            self.assertEqual(spawn_req["decision"], "allow", spawn_req)
            c_payload = {"conversationId": "sec-req-child", "workspacePaths": [str(ws)], "lastUserInput": spawn_req["overwrite"]["Prompt"]}
            _run_hook("session_start.py", c_payload, cwd=ws, home_root=root)
            c_stop = json.loads(_run_hook("stop_gate.py", {**c_payload, "fullyIdle": True}, cwd=ws, home_root=root).stdout)
            self.assertEqual(c_stop["decision"], "allow", c_stop)
            stop_after = json.loads(_run_hook(
                "stop_gate.py", {**payload, "fullyIdle": True}, cwd=ws, home_root=root,
            ).stdout)
            self.assertEqual(stop_after["decision"], "allow", stop_after)
            self.assertFalse(stop_after.get("unverified", False), stop_after)


if __name__ == "__main__":
    unittest.main()
