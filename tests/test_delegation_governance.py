"""Permanent regression tests for delegation hooks and independent-review governance.

Incident A (Lesson Forge):
- Provisional root session blocked `invoke_subagent`.
- Blocking delegation without a formal contract is intentional security
  enforcement; the defects were (1) unhelpful recovery diagnostics assuming
  `gravitas` is on PATH and using literal `<id>` placeholders, and
  (2) `delegation_policy='required'` was accepted by schemas/init/pre_tool but
  never enforced by `stop_gate.py`, allowing self-review to bypass it.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import evidence_chain
from session_context import conversation_key


def _env(workspace: Path) -> dict[str, str]:
    env = os.environ.copy()
    home = str(workspace / ".test-home")
    env["HOME"] = home
    if os.name == "nt":
        env["USERPROFILE"] = home
    return env


def _run_hook(script: str, payload: dict | None, *, cwd: Path, args: tuple[str, ...] = ()) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        input=json.dumps(payload) if payload is not None else None,
        text=True,
        capture_output=True,
        cwd=cwd,
        env=_env(cwd),
        timeout=20.0,
        check=False,
    )


def _run_cli(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "gravitas_cli.py"), *args],
        text=True,
        capture_output=True,
        cwd=cwd,
        env=_env(cwd),
        timeout=20.0,
        check=False,
    )


def _formal_contract(workspace: Path, *, delegation_policy: str = "required") -> dict:
    return {
        "mode": "implement",
        "objective": "Delegation governance regression test",
        "allowed_write_scope": [str(workspace.resolve())],
        "acceptance_criteria": [
            {"id": "AC1", "statement": "Criterion verified", "validators": ["unit"]},
        ],
        "validators": [
            {"id": "unit", "command": [sys.executable, "-c", "pass"], "criterion_ids": ["AC1"]},
        ],
        "required_validators": ["unit"],
        "delegation_policy": delegation_policy,
        "budget": "balanced",
    }


def _pass_validator(workspace: Path, session_dir: Path, criterion: str = "AC1") -> None:
    res = _run_hook(
        "validator_runner.py",
        None,
        cwd=workspace,
        args=("--session-dir", str(session_dir), "--validator-id", "unit", "--criterion-id", criterion,
              "--", sys.executable, "-c", "pass"),
    )
    if res.returncode != 0:
        raise AssertionError(f"validator_runner failed: {res.stderr or res.stdout}")


class DelegationGovernanceTests(unittest.TestCase):
    def _bootstrap(self, workspace: Path, conv_id: str) -> tuple[dict, Path, dict]:
        payload = {
            "conversationId": conv_id,
            "workspacePaths": [str(workspace)],
            "lastUserInput": "Run task with independent review",
        }
        start = _run_hook("session_start.py", payload, cwd=workspace)
        self.assertEqual(start.returncode, 0, start.stderr)
        start_json = json.loads(start.stdout)
        key = conversation_key(payload)
        assert key is not None
        return payload, workspace / ".gravitas" / "sessions" / key, start_json

    def test_provisional_root_denies_delegation_with_actionable_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            payload, session_dir, start_json = self._bootstrap(ws, "prov-actionable")
            notice = start_json["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("gravitas formalize", notice)
            self.assertIn("init_session.py", notice)
            rel_session_dir = str(session_dir.relative_to(ws))
            self.assertIn(rel_session_dir, notice)
            self.assertNotIn("<id>", notice)

            spawn = _run_hook(
                "pre_tool.py",
                {**payload, "toolCall": {"name": "invoke_subagent", "args": {"Role": "research", "Prompt": "Review"}}},
                cwd=ws,
            )
            decision = json.loads(spawn.stdout)
            self.assertEqual(decision["decision"], "deny", decision)
            reason = decision["reason"]
            self.assertIn("gravitas formalize", reason)
            self.assertIn("init_session.py", reason)
            self.assertIn("--formalize", reason)
            self.assertIn(rel_session_dir, reason)
            self.assertIn("--contract <file>", reason)
            self.assertIn("self-review", reason.lower())
            self.assertNotIn("<id>", reason)

            # Fallback init_session.py --formalize using --session-dir works without gravitas on PATH.
            contract_file = ws / "formal.json"
            contract_file.write_text(json.dumps(_formal_contract(ws, delegation_policy="allowed")), encoding="utf-8")
            promoted = _run_hook(
                "init_session.py",
                None,
                cwd=ws,
                args=("--formalize", "--session-dir", str(session_dir), "--contract", str(contract_file)),
            )
            self.assertEqual(promoted.returncode, 0, promoted.stderr or promoted.stdout)

            # Delegation now succeeds.
            allowed = _run_hook(
                "pre_tool.py",
                {**payload, "toolCall": {"name": "invoke_subagent", "args": {"Role": "research", "Prompt": "Review"}}},
                cwd=ws,
            )
            self.assertEqual(json.loads(allowed.stdout)["decision"], "allow", allowed.stdout)

    def test_required_delegation_cannot_be_satisfied_by_self_review_or_cancelled_child(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            payload, session_dir, _ = self._bootstrap(ws, "req-gov")
            contract_file = ws / "formal.json"
            contract_file.write_text(json.dumps(_formal_contract(ws, delegation_policy="required")), encoding="utf-8")
            res = _run_cli("formalize", "--session-dir", str(session_dir), "--contract", str(contract_file), cwd=ws)
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)

            # Record self_review evidence and passing parent validator: still MUST block!
            anchor_root = ws / ".test-home" / ".gravitas" / "anchors"
            with patch.object(
                evidence_chain,
                "anchor_path",
                side_effect=lambda session: anchor_root / f"{evidence_chain._session_key(session)}.jsonl",
            ):
                evidence_chain.append_evidence(session_dir, {
                    "source": "self_review",
                    "criterion_ids": ["AC1"],
                    "verdict": "PASS",
                    "evidence": "inline self-review",
                })
            _pass_validator(ws, session_dir, "AC1")

            stop_no_child = json.loads(_run_hook("stop_gate.py", {**payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(stop_no_child["decision"], "continue", stop_no_child)
            self.assertIn("delegation_policy='required'", stop_no_child["reason"])

            # Spawn and cancel child: cancelled child MUST NOT satisfy delegation_policy='required'.
            spawn = json.loads(_run_hook(
                "pre_tool.py",
                {**payload, "toolCall": {"name": "invoke_subagent", "args": {"Role": "research", "ReadOnly": True, "Prompt": "Review 1"}}},
                cwd=ws,
            ).stdout)
            child1_payload = {"conversationId": "req-child-1", "workspacePaths": [str(ws)], "lastUserInput": spawn["overwrite"]["Prompt"]}
            _run_hook("session_start.py", child1_payload, cwd=ws)
            child1_key = conversation_key(child1_payload)
            assert child1_key is not None
            _run_cli("cancel-children", "--session-dir", str(session_dir), "--child-key", child1_key, "--reason", "aborted", cwd=ws)

            stop_cancelled = json.loads(_run_hook("stop_gate.py", {**payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(stop_cancelled["decision"], "continue", stop_cancelled)
            self.assertIn("delegation_policy='required'", stop_cancelled["reason"])

            # Completed independent child review satisfies delegation_policy='required'.
            spawn2 = json.loads(_run_hook(
                "pre_tool.py",
                {**payload, "toolCall": {"name": "invoke_subagent", "args": {"Role": "research", "ReadOnly": True, "Prompt": "Review 2"}}},
                cwd=ws,
            ).stdout)
            child2_payload = {"conversationId": "req-child-2", "workspacePaths": [str(ws)], "lastUserInput": spawn2["overwrite"]["Prompt"]}
            _run_hook("session_start.py", child2_payload, cwd=ws)
            child_stop = json.loads(_run_hook("stop_gate.py", {**child2_payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(child_stop["decision"], "allow", child_stop)

            stop_ok = json.loads(_run_hook("stop_gate.py", {**payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(stop_ok["decision"], "allow", stop_ok)

    def test_malformed_policy_advisory_bypass_and_forged_child_state_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            payload, session_dir, _ = self._bootstrap(ws, "gov-bypass")
            contract_file = ws / "formal.json"
            contract_file.write_text(json.dumps(_formal_contract(ws, delegation_policy="required")), encoding="utf-8")
            _run_cli("formalize", "--session-dir", str(session_dir), "--contract", str(contract_file), cwd=ws)
            _pass_validator(ws, session_dir, "AC1")

            # (a) Forged state.json child_sessions entry with status='complete' must NOT satisfy required delegation.
            state = json.loads((session_dir / "state.json").read_text(encoding="utf-8"))
            state["child_sessions"] = [{"key": "conversation-forged0000000000000000", "status": "complete"}]
            (session_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
            forged_stop = json.loads(_run_hook("stop_gate.py", {**payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(forged_stop["decision"], "continue", forged_stop)
            self.assertIn("delegation_policy='required'", forged_stop["reason"])

            # (b) Malformed delegation_policy fails closed in stop_gate.
            contract = json.loads((session_dir / "contract.json").read_text(encoding="utf-8"))
            contract["delegation_policy"] = "REQUIRED"
            (session_dir / "contract.json").write_text(json.dumps(contract), encoding="utf-8")
            bad_stop = json.loads(_run_hook("stop_gate.py", {**payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(bad_stop["decision"], "continue", bad_stop)
            self.assertIn("invalid delegation_policy", bad_stop["reason"])

            # (c) Advisory non-provisional root with delegation_policy='required' cannot early-return allow.
            contract["delegation_policy"] = "required"
            contract["advisory"] = True
            contract["acceptance_criteria"] = []
            (session_dir / "contract.json").write_text(json.dumps(contract), encoding="utf-8")
            adv_stop = json.loads(_run_hook("stop_gate.py", {**payload, "fullyIdle": True}, cwd=ws).stdout)
            self.assertEqual(adv_stop["decision"], "continue", adv_stop)
            self.assertIn("delegation_policy='required'", adv_stop["reason"])


if __name__ == "__main__":
    unittest.main()
