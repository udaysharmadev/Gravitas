"""Regression tests for plugins/gravitas-antigravity/scripts/session_status.py."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "plugins" / "gravitas-antigravity" / "scripts" / "session_status.py"


def _run_status(session_dir: Path, *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--session-dir", str(session_dir)],
        capture_output=True,
        env=env,
        check=False,
    )


class TestSessionStatus(unittest.TestCase):
    def _write_session(
        self,
        root: Path,
        contract: dict,
        *,
        state: dict | None = None,
        evidence: list[dict] | None = None,
    ) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        (root / "state.json").write_text(
            json.dumps(state or {"phase": "verify"}, ensure_ascii=False),
            encoding="utf-8",
        )
        (root / "contract.json").write_text(
            json.dumps(contract, ensure_ascii=False),
            encoding="utf-8",
        )
        lines = [json.dumps(entry, ensure_ascii=False) for entry in (evidence or [])]
        (root / "evidence.jsonl").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return root

    def test_schema_valid_contract_with_validator_criterion_ids_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session = self._write_session(
                Path(tmp),
                {
                    "task_id": "T-1",
                    "mode": "implement",
                    "objective": "Fix status reporter",
                    "acceptance_criteria": [
                        {"id": "AC-001", "statement": "Tests pass"},
                        {"id": "AC-002", "statement": "Docs updated"},
                    ],
                    "risk_level": "low",
                    "budget_profile": "eco",
                    "allowed_write_scope": ["a.py"],
                    "validators": [{"id": "VAL-001", "command": ["python", "-V"]}],
                    "required_validators": ["VAL-001"],
                },
                evidence=[
                    {
                        "source": "validator",
                        "timestamp": "2026-12-20T00:00:00Z",
                        "validator_id": "VAL-001",
                        "criterion_ids": ["AC-001"],
                        "verdict": "PASS",
                    }
                ],
            )
            result = _run_status(session)
            stdout = result.stdout.decode("utf-8", errors="replace")
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
            self.assertIn("Budget: eco", stdout)
            self.assertIn("Acceptance Criteria: 1/2 satisfied", stdout)
            self.assertIn("[PASS] AC-001: Tests pass", stdout)
            self.assertIn("[PENDING] AC-002: Docs updated", stdout)
            self.assertIn("Next action:", stdout)

    def test_schema_valid_contract_with_empty_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session = self._write_session(
                Path(tmp),
                {
                    "task_id": "T-2",
                    "mode": "implement",
                    "objective": "Check empty evidence",
                    "acceptance_criteria": [{"id": "AC-001", "statement": "Passes"}],
                    "risk_level": "low",
                    "budget_profile": "deep",
                    "allowed_write_scope": ["a.py"],
                    "validators": [{"id": "VAL-001", "command": ["python", "-V"]}],
                    "required_validators": ["VAL-001"],
                },
            )
            result = _run_status(session)
            stdout = result.stdout.decode("utf-8", errors="replace")
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
            self.assertIn("Budget: deep", stdout)
            self.assertIn("Acceptance Criteria: 0/1 satisfied", stdout)
            self.assertIn("[PENDING] AC-001: Passes", stdout)

    def test_legacy_string_criteria_and_criterion_field(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session = self._write_session(
                Path(tmp),
                {
                    "mode": "implement",
                    "budget": "strict",
                    "acceptance_criteria": ["legacy-1"],
                },
                evidence=[
                    {
                        "source": "test_run",
                        "timestamp": "2026-12-20T00:00:00Z",
                        "criterion": "legacy-1",
                        "verdict": "PASS",
                    }
                ],
            )
            result = _run_status(session)
            stdout = result.stdout.decode("utf-8", errors="replace")
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
            self.assertIn("Budget: strict", stdout)
            self.assertIn("Acceptance Criteria: 1/1 satisfied", stdout)
            self.assertIn("[PASS] legacy-1", stdout)
            self.assertIn("All criteria satisfied.", stdout)

    def test_utf8_content_with_pythonutf8_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session = self._write_session(
                Path(tmp),
                {
                    "task_id": "T-3",
                    "mode": "implement",
                    "objective": "quote \u201d test",
                    "acceptance_criteria": [{"id": "AC-001", "statement": "quote \u201d pass"}],
                    "risk_level": "low",
                    "budget_profile": "balanced",
                    "allowed_write_scope": ["a.py"],
                    "validators": [{"id": "VAL-001", "command": ["python", "-V"]}],
                    "required_validators": ["VAL-001"],
                },
                state={"phase": "verify", "next_action": "finish \u201d step"},
                evidence=[
                    {
                        "source": "validator",
                        "timestamp": "2026-12-20T00:00:00Z",
                        "validator_id": "VAL-001",
                        "criterion_ids": ["AC-001"],
                        "verdict": "PASS",
                    }
                ],
            )
            env = {**os.environ, "PYTHONUTF8": "0"}
            result = _run_status(session, env=env)
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
            stdout = result.stdout.decode("utf-8", errors="replace")
            self.assertIn("Acceptance Criteria: 1/1 satisfied", stdout)


if __name__ == "__main__":
    unittest.main()
