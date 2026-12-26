"""Scoped child sessions: derivation invariants, handoff, parent gate."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / "plugins" / "gravitas-antigravity" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import child_session
import evidence_chain
from gravitas_evidence import criterion_states
from validator_runner import validate_invocation
from child_session import (
    cancel_children,
    complete_child_handoff,
    derive_child_contract,
    expire_children,
    incomplete_children,
    register_child,
)


def run_script(name, payload=None, *args, cwd):
    env = os.environ.copy()
    isolated_home = str(Path(cwd) / ".test-user-home")
    env["HOME"] = isolated_home
    if os.name == "nt":
        env["USERPROFILE"] = isolated_home
    return subprocess.run(
        [sys.executable, str(SCRIPTS / name), *args],
        input=json.dumps(payload) if payload is not None else None,
        text=True,
        capture_output=True,
        cwd=cwd,
        env=env,
        check=False,
    )


PARENT = {
    "mode": "implement",
    "objective": "parent task",
    "acceptance_criteria": [
        {"id": "AC1", "statement": "first"},
        {"id": "AC2", "statement": "second"},
    ],
    "allowed_write_scope": ["."],
    "validators": [
        {"id": "unit", "command": [sys.executable, "-c", "pass"], "criterion_ids": ["AC1"]},
        {"id": "docs", "command": [sys.executable, "-c", "pass"], "criterion_ids": ["AC2"]},
    ],
    "required_validators": ["unit"],
    "optional_validators": ["docs"],
    "budget": "balanced",
}


def validator_entry(criterion_ids):
    return {
        "source": "validator",
        "validator_id": "unit",
        "criterion_ids": list(criterion_ids),
        "verdict": "PASS",
        "exit_code": 0,
        "event_hash": "abc123",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def isolate_anchors(test, root):
    # Match the isolated home used by run_script without touching the user's
    # actual anchor store when handoff runs in the test process.
    anchor_root = root / ".test-user-home" / ".gravitas" / "anchors"
    replacement = patch.object(
        evidence_chain, "anchor_path",
        side_effect=lambda session: anchor_root / f"{evidence_chain._session_key(session)}.jsonl",
    )
    replacement.start()
    test.addCleanup(replacement.stop)


class StateLockTests(unittest.TestCase):
    def test_thread_lock_is_shared_for_resolved_session_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Path(tmp) / "session"
            session.mkdir()
            barrier = threading.Barrier(8)

            def get_lock(_):
                barrier.wait(timeout=5)
                return child_session._thread_lock_for(session / ".")

            with ThreadPoolExecutor(max_workers=8) as pool:
                locks = list(pool.map(get_lock, range(8)))
            self.assertTrue(all(lock is locks[0] for lock in locks))


class DeriveTests(unittest.TestCase):
    def test_parallel_spawn_with_overlapping_scope_becomes_explicitly_advisory(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / "parent"
            parent.mkdir()
            (parent / "state.json").write_text("{}")
            specs = [{"Role": "coder", "Prompt": "First"}, {"Role": "coder", "Prompt": "Second"}]
            with patch.object(child_session, "PENDING_ROOT", Path(tmp) / "pending"):
                pending, updated = child_session.register_pending_spawns(parent, PARENT, specs)
            self.assertRegex(pending[0]["child_key"], r"^child-[0-9a-f]{32}$")
            self.assertEqual(pending[0]["contract"]["mode"], "implement")
            self.assertEqual(pending[1]["contract"]["mode"], "research")
            self.assertEqual(pending[1]["contract"]["allowed_write_scope"], [])
            self.assertIn("overlapping or unknown write scope", updated[1]["Prompt"])
            state = json.loads((parent / "state.json").read_text())
            self.assertEqual([child["scope"] for child in state["child_sessions"]], [["."], []])

    def test_scope_registration_is_atomic_and_detects_containment(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / "parent"
            parent.mkdir()
            (parent / "state.json").write_text("{}")
            scope = str(Path(tmp) / "src")
            def attempt(index):
                try:
                    register_child(parent, f"child-{index}", ["AC1"], scope=[scope])
                    return True
                except child_session.ChildScopeConflict:
                    return False
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(attempt, range(8)))
            self.assertEqual(sum(results), 1)
            with self.assertRaises(child_session.ChildScopeConflict):
                register_child(parent, "nested", ["AC1"], scope=[scope + "/nested"])
            register_child(parent, "separate", ["AC1"], scope=[str(Path(tmp) / "other")])
            register_child(parent, "reader", [], scope=[])

    def test_scope_overlap_respects_case_insensitive_volumes(self):
        with patch("gravitas_policy.case_insensitive_fs", return_value=True):
            self.assertTrue(child_session.scopes_overlap(["src/API"], ["src/api/nested"]))

    def test_valid_child_contract(self):
        child = derive_child_contract(
            PARENT, scope=["."], criteria=["AC1"], mode="implement",
            parent_session="psess",
        )
        self.assertEqual(child["mode"], "implement")
        self.assertEqual(child["allowed_write_scope"], ["."])
        self.assertEqual(child["parent_session"], "psess")

    def test_mutating_child_inherits_only_applicable_parent_validators(self):
        command = PARENT["validators"][0]["command"]
        child = derive_child_contract(PARENT, scope=["."], criteria=["AC1"], mode="implement")
        self.assertEqual(child["acceptance_criteria"], [
            {"id": "AC1", "statement": "first", "validators": ["unit"]}
        ])
        self.assertEqual(child["validators"], [
            {"id": "unit", "command": command, "criterion_ids": ["AC1"]}
        ])
        self.assertEqual(child["required_validators"], ["unit"])
        self.assertEqual(child["optional_validators"], [])
        validate_invocation(child, "unit", ["AC1"], command)
        with self.assertRaisesRegex(ValueError, "not declared"):
            validate_invocation(child, "docs", ["AC1"], PARENT["validators"][1]["command"])

    def test_read_only_child_has_no_inherited_mutation_validators(self):
        child = derive_child_contract(
            PARENT, scope=[], criteria=["AC1"], mode="research", advisory=True
        )
        self.assertEqual(child["acceptance_criteria"], [])
        self.assertEqual(child.get("validators", []), [])
        self.assertEqual(child.get("required_validators", []), [])
        self.assertEqual(child.get("optional_validators", []), [])

    def test_authority_digest_binds_validator_commands_and_requirements(self):
        child = derive_child_contract(PARENT, scope=["."], criteria=["AC1"], mode="implement")
        changed = dict(child)
        changed["validators"] = [dict(child["validators"][0], command=[sys.executable, "-c", "print(1)"])]
        self.assertNotEqual(child_session.authority_digest(child), child_session.authority_digest(changed))
        changed = dict(child, required_validators=[])
        self.assertNotEqual(child_session.authority_digest(child), child_session.authority_digest(changed))

    def test_child_scope_is_intersected_with_parent_scope(self):
        parent = dict(PARENT, allowed_write_scope=["src"])
        child = child_session.plan_child_contract(
            parent,
            {"Role": "coder", "Prompt": "Edit the API", "Criteria": ["AC1"],
             "AllowedWriteScope": ["src/api", "outside"]},
            parent_session="parent",
        )
        self.assertEqual(child["allowed_write_scope"], ["src/api"])
        self.assertEqual(child["mode"], "implement")

    def test_disjoint_requested_scope_becomes_advisory(self):
        parent = dict(PARENT, allowed_write_scope=["src"])
        child = child_session.plan_child_contract(
            parent,
            {"Role": "coder", "Prompt": "Edit docs", "Criteria": ["AC1"],
             "AllowedWriteScope": ["docs"]},
            parent_session="parent",
        )
        self.assertEqual(child["delegation"], "advisory")
        self.assertEqual(child["mode"], "research")
        self.assertEqual(child["allowed_write_scope"], [])

    def test_scope_escape_denied(self):
        parent = dict(PARENT, allowed_write_scope=["src"])
        with self.assertRaisesRegex(ValueError, "escapes parent scope"):
            derive_child_contract(parent, scope=["other"], criteria=["AC1"], mode="implement")

    def test_scope_subset_allowed(self):
        parent = dict(PARENT, allowed_write_scope=["src"])
        child = derive_child_contract(parent, scope=["src/api"], criteria=["AC1"], mode="plan")
        self.assertEqual(child["allowed_write_scope"], ["src/api"])

    def test_read_only_child_of_implement_allowed(self):
        child = derive_child_contract(PARENT, scope=[], criteria=["AC1"], mode="research")
        self.assertEqual(child["mode"], "research")

    def test_mode_escalation_denied(self):
        parent = dict(PARENT, mode="plan")
        with self.assertRaisesRegex(ValueError, "escalation"):
            derive_child_contract(parent, scope=[], criteria=["AC1"], mode="implement")

    def test_unknown_criterion_denied(self):
        with self.assertRaisesRegex(ValueError, "not in the parent contract"):
            derive_child_contract(PARENT, scope=["."], criteria=["AC9"], mode="implement")

    def test_empty_criteria_denied(self):
        with self.assertRaises(ValueError):
            derive_child_contract(PARENT, scope=["."], criteria=[], mode="implement")

    def test_forbidden_scope_is_inherited_and_cannot_be_delegated_into(self):
        parent = dict(PARENT, forbidden_scope=["secrets"])
        child = derive_child_contract(parent, scope=["src"], criteria=["AC1"], mode="implement")
        self.assertEqual(child["forbidden_scope"], ["secrets"])
        with self.assertRaisesRegex(ValueError, "forbidden"):
            derive_child_contract(parent, scope=["secrets"], criteria=["AC1"], mode="implement")


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.parent = self.root / "parent"
        self.child = self.root / "child"
        self.parent.mkdir()
        self.child.mkdir()
        (self.parent / "state.json").write_text(json.dumps({}))
        (self.parent / "contract.json").write_text(json.dumps(PARENT))
        isolate_anchors(self, self.root)
        root_patch = patch.object(child_session, "SESSION_ROOT", self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)

    def tearDown(self):
        self.temp.cleanup()

    def prepare_handoff_child(self, contract):
        requested = {"allowed_write_scope": ["."], **contract}
        criteria = [item["id"] for item in requested["acceptance_criteria"]]
        parent_contract = json.loads((self.parent / "contract.json").read_text())
        contract = derive_child_contract(
            parent_contract,
            scope=requested["allowed_write_scope"],
            criteria=criteria,
            mode=requested["mode"],
            objective=requested.get("objective", ""),
            parent_session="parent",
            advisory=requested.get("advisory", False),
        )
        contract["child_key"] = "pending-child"
        digest = child_session.authority_digest(contract)
        register_child(self.parent, "pending-child", criteria, authority=digest)
        child_session.claim_child(self.parent, "pending-child", "child", criteria, authority=digest)
        child_session._write_child_session(self.child, contract,
                                           {"parent_session": "parent", "child_key": "pending-child"})
        return json.loads((self.child / "contract.json").read_text())

    def test_register_and_duplicate(self):
        register_child(self.parent, "child", ["AC1"])
        self.assertEqual(incomplete_children(self.parent), ["child"])
        with self.assertRaisesRegex(ValueError, "already registered"):
            register_child(self.parent, "child", ["AC1"])

    def test_claim_cannot_replace_parent_criteria_or_alias_another_child(self):
        register_child(self.parent, "pending-a", ["AC1"])
        with self.assertRaisesRegex(ValueError, "criteria differ"):
            child_session.claim_child(self.parent, "pending-a", "actual", ["AC2"])
        self.assertEqual(incomplete_children(self.parent), ["pending-a"])
        child_session.claim_child(self.parent, "pending-a", "actual", ["AC1"])
        child_session.claim_child(self.parent, "pending-a", "actual", ["AC1"])
        with self.assertRaisesRegex(ValueError, "not registered"):
            child_session.claim_child(self.parent, "pending-b", "actual", ["AC1"])
        self.assertEqual(incomplete_children(self.parent), ["actual"])

    def test_active_legacy_sibling_blocks_child_until_completed(self):
        contract = self.prepare_handoff_child({
            "mode": "implement", "allowed_write_scope": ["."],
            "acceptance_criteria": [{"id": "AC1", "statement": "first"}],
        })
        child_session.validate_child_authority(self.child, contract)
        register_child(self.parent, "legacy-sibling", ["AC1"])
        with self.assertRaisesRegex(child_session.ChildScopeConflict, "overlaps or is unknown"):
            child_session.validate_child_authority(self.child, contract)
        state = json.loads((self.parent / "state.json").read_text())
        next(item for item in state["child_sessions"] if item["key"] == "legacy-sibling")["status"] = "complete"
        child_session.save_state(self.parent, state)
        child_session.validate_child_authority(self.child, contract)

    def test_sibling_scope_alias_change_is_rechecked(self):
        first, second = self.root / "first", self.root / "second"
        first.mkdir()
        second.mkdir()
        alias = self.root / "alias"
        try:
            alias.symlink_to(second, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"symlinks unavailable: {error}")
        (self.parent / "contract.json").write_text(json.dumps({**PARENT, "allowed_write_scope": [str(self.root)]}))
        contract = self.prepare_handoff_child({
            "mode": "implement", "allowed_write_scope": [str(first)],
            "acceptance_criteria": [{"id": "AC1", "statement": "first"}],
        })
        state = json.loads((self.parent / "state.json").read_text())
        state["child_sessions"][0]["scope"] = [str(first)]
        child_session.save_state(self.parent, state)
        register_child(self.parent, "sibling", ["AC1"], scope=[str(alias)])
        child_session.validate_child_authority(self.child, contract)
        alias.unlink()
        alias.symlink_to(first, target_is_directory=True)
        with self.assertRaises(child_session.ChildScopeConflict):
            child_session.validate_child_authority(self.child, contract)

    def test_failed_claim_does_not_initialize_child_session(self):
        contract = derive_child_contract(
            PARENT, scope=["."], criteria=["AC2"], mode="implement", parent_session="parent"
        )
        contract["child_key"] = "pending-a"
        pending = {"child_key": "pending-a", "parent_session": "parent",
                   "contract": contract}
        register_child(self.parent, "pending-a", ["AC1"], authority=child_session.authority_digest(contract))
        pending_path = self.root / "pending.json"
        pending_path.write_text(json.dumps(pending))
        with patch.object(child_session, "SESSION_ROOT", self.root), \
             patch.object(child_session, "session_dir_for_payload", return_value=None), \
             patch.object(child_session, "find_pending_child", return_value=(pending, pending_path)), \
             patch.object(child_session, "conversation_key", return_value="new-child"):
            with self.assertRaisesRegex(ValueError, "criteria differ"):
                child_session.claim_pending_child({})
        self.assertFalse((self.root / "new-child" / "contract.json").exists())
        self.assertTrue(pending_path.exists())

    def test_claim_can_resume_after_session_initialization_failure(self):
        contract = derive_child_contract(
            PARENT, scope=["."], criteria=["AC1"], mode="implement", parent_session="parent"
        )
        contract["child_key"] = "pending-a"
        pending = {"child_key": "pending-a", "parent_session": "parent",
                   "contract": contract}
        register_child(self.parent, "pending-a", ["AC1"], authority=child_session.authority_digest(contract))
        pending_path = self.root / "pending.json"
        pending_path.write_text(json.dumps(pending))
        with patch.object(child_session, "SESSION_ROOT", self.root), \
             patch.object(child_session, "session_dir_for_payload", return_value=None), \
             patch.object(child_session, "find_pending_child", return_value=(pending, pending_path)), \
             patch.object(child_session, "conversation_key", return_value="new-child"):
            with patch.object(child_session, "_write_child_session", side_effect=OSError("interrupted")):
                with self.assertRaisesRegex(OSError, "interrupted"):
                    child_session.claim_pending_child({})
            self.assertEqual(incomplete_children(self.parent), ["new-child"])
            self.assertFalse((self.root / "new-child" / "contract.json").exists())
            child_session.claim_pending_child({})
        self.assertTrue((self.root / "new-child" / "state.json").is_file())
        self.assertTrue((self.root / "new-child" / "contract.json").is_file())

    def test_claim_rejects_revoked_parent_or_changed_child_authority(self):
        contract = {"mode": "implement", "allowed_write_scope": ["."],
                    "acceptance_criteria": [{"id": "AC1"}]}
        register_child(self.parent, "pending-a", ["AC1"], authority=child_session.authority_digest(contract))
        pending = {"child_key": "pending-a", "parent_session": "parent", "contract": contract}
        pending_path = self.root / "pending.json"
        pending_path.write_text(json.dumps(pending))
        with patch.object(child_session, "SESSION_ROOT", self.root), \
             patch.object(child_session, "session_dir_for_payload", return_value=None), \
             patch.object(child_session, "find_pending_child", return_value=(pending, pending_path)), \
             patch.object(child_session, "conversation_key", return_value="new-child"):
            (self.parent / "contract.json").write_text(json.dumps({**PARENT, "mode": "research"}))
            with self.assertRaisesRegex(ValueError, "mode escalation"):
                child_session.claim_pending_child({})
            (self.parent / "contract.json").write_text(json.dumps(PARENT))
            pending["contract"] = {**contract, "mode": "debug"}
            with self.assertRaisesRegex(ValueError, "authority"):
                child_session.claim_pending_child({})
        self.assertEqual(incomplete_children(self.parent), ["pending-a"])
        self.assertFalse((self.root / "new-child" / "contract.json").exists())

    def test_parent_validator_change_revokes_existing_child_authority(self):
        contract = derive_child_contract(
            PARENT, scope=["."], criteria=["AC1"], mode="implement",
            parent_session="parent",
        )
        contract["child_key"] = "pending-child"
        register_child(self.parent, "pending-child", ["AC1"],
                       authority=child_session.authority_digest(contract), scope=["."],
                       expires_at="2099-01-01T00:00:00+00:00")
        child_session.claim_child(self.parent, "pending-child", "child", ["AC1"],
                                  authority=child_session.authority_digest(contract))
        child_session._write_child_session(self.child, contract,
                                           {"parent_session": "parent", "child_key": "pending-child"})
        changed_parent = json.loads(json.dumps(PARENT))
        changed_parent["validators"][0]["command"] = [sys.executable, "-c", "print('changed')"]
        (self.parent / "contract.json").write_text(json.dumps(changed_parent))
        with self.assertRaisesRegex(ValueError, "authority no longer matches"):
            child_session.validate_child_authority(
                self.child, json.loads((self.child / "contract.json").read_text())
            )

    def test_parent_session_path_cannot_escape_session_root(self):
        for value in ("../other", "/tmp/other", "..", "dir\\child"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                child_session._session_path(value)

    def test_identical_pending_prompts_are_not_claimed_by_digest(self):
        pending_root = self.root / "pending"
        pending_root.mkdir()
        for key in ("child-a", "child-b"):
            (pending_root / (key + ".json")).write_text(json.dumps({
                "child_key": key, "prompt_sha256": child_session.prompt_digest("same prompt")
            }))
        with patch.object(child_session, "PENDING_ROOT", pending_root):
            self.assertIsNone(child_session.find_pending_child({"lastUserInput": "same prompt"}))
            result = child_session.find_pending_child({"lastUserInput": "same prompt [GRAVITAS-CHILD:child-b]"})
            self.assertEqual(result[0]["child_key"], "child-b")
            (pending_root / "child-b.json").write_text(json.dumps({"child_key": "child-a"}))
            self.assertIsNone(child_session.find_pending_child({"lastUserInput": "[GRAVITAS-CHILD:child-b]"}))

    def test_nested_child_rechecks_all_ancestors(self):
        middle = self.root / "middle"
        leaf = self.root / "leaf"
        middle_contract = derive_child_contract(PARENT, scope=["."], criteria=["AC1"],
                                                mode="implement", parent_session="parent")
        middle_contract["child_key"] = "pending-middle"
        register_child(self.parent, "pending-middle", ["AC1"], authority=child_session.authority_digest(middle_contract))
        child_session.claim_child(self.parent, "pending-middle", "middle", ["AC1"],
                                  authority=child_session.authority_digest(middle_contract))
        child_session._write_child_session(middle, middle_contract,
                                           {"parent_session": "parent", "child_key": "pending-middle"})
        leaf_contract = derive_child_contract(middle_contract, scope=["."], criteria=["AC1"],
                                              mode="implement", parent_session="middle")
        leaf_contract["child_key"] = "pending-leaf"
        register_child(middle, "pending-leaf", ["AC1"], authority=child_session.authority_digest(leaf_contract))
        child_session.claim_child(middle, "pending-leaf", "leaf", ["AC1"],
                                  authority=child_session.authority_digest(leaf_contract))
        child_session._write_child_session(leaf, leaf_contract,
                                           {"parent_session": "middle", "child_key": "pending-leaf"})
        with patch.object(child_session, "SESSION_ROOT", self.root):
            child_session.validate_child_authority(leaf, leaf_contract)
            (self.parent / "contract.json").write_text(json.dumps({**PARENT, "mode": "research"}))
            with self.assertRaisesRegex(ValueError, "mode escalation"):
                child_session.validate_child_authority(leaf, leaf_contract)

    def test_handoff_requires_child_evidence(self):
        self.prepare_handoff_child({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "first"}],
        })
        (self.child / "evidence.jsonl").write_text("")
        with self.assertRaisesRegex(ValueError, "no fresh PASS"):
            complete_child_handoff(self.parent, self.child, ["AC1"])
        self.assertEqual(incomplete_children(self.parent), ["child"])

    def test_handoff_marks_complete_on_fresh_pass(self):
        command = [sys.executable, "-c", "pass"]
        self.prepare_handoff_child({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "first", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        })
        result = run_script("validator_runner.py", None, "--session-dir", str(self.child),
                            "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
                            cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        complete_child_handoff(self.parent, self.child, ["AC1"])
        self.assertEqual(incomplete_children(self.parent), [])
        parent_evidence_once = child_session.load_evidence(self.parent)
        # Idempotent repeated handoff succeeds without duplicating propagated evidence.
        complete_child_handoff(self.parent, self.child, ["AC1"])
        self.assertEqual(incomplete_children(self.parent), [])
        self.assertEqual(len(child_session.load_evidence(self.parent)), len(parent_evidence_once))
        parent_state = json.loads((self.parent / "state.json").read_text())
        self.assertEqual(parent_state["child_sessions"][0]["status"], "complete")

    def test_handoff_rejects_cancelled_or_revoked_delegation(self):
        command = [sys.executable, "-c", "pass"]
        self.prepare_handoff_child({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "first", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        })
        result = run_script("validator_runner.py", None, "--session-dir", str(self.child),
                            "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
                            cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        state_path = self.parent / "state.json"
        state = json.loads(state_path.read_text())
        state["child_sessions"][0]["status"] = "cancelled"
        state_path.write_text(json.dumps(state))
        with self.assertRaisesRegex(ValueError, "not registered"):
            complete_child_handoff(self.parent, self.child)
        self.assertEqual(json.loads(state_path.read_text())["child_sessions"][0]["status"], "cancelled")
        state["child_sessions"][0]["status"] = "incomplete"
        state_path.write_text(json.dumps(state))
        (self.parent / "contract.json").write_text(json.dumps({**PARENT, "mode": "research"}))
        with self.assertRaisesRegex(ValueError, "mode escalation"):
            complete_child_handoff(self.parent, self.child)
        self.assertEqual(incomplete_children(self.parent), ["child"])

    def test_parent_cancellation_revokes_child_authority_without_credit(self):
        command = [sys.executable, "-c", "pass"]
        contract = self.prepare_handoff_child({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "first", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        })
        result = run_script("validator_runner.py", None, "--session-dir", str(self.child),
                            "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
                            cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(cancel_children(self.parent, reason="parent cancelled"), ["child"])
        self.assertEqual(incomplete_children(self.parent), [])
        with self.assertRaisesRegex(ValueError, "not registered"):
            child_session.validate_child_authority(self.child, contract)
        with self.assertRaisesRegex(ValueError, "not registered"):
            complete_child_handoff(self.parent, self.child)
        self.assertFalse((self.parent / "evidence.jsonl").exists())

    def test_timeout_revokes_registration_and_removes_orphaned_pending_spawn(self):
        pending_root = self.root / "pending-children"
        pending_root.mkdir()
        pending = pending_root / "pending-child.json"
        pending.write_text("{}")
        past = datetime(2026, 12, 1, tzinfo=timezone.utc)
        register_child(self.parent, "pending-child", ["AC1"], status="pending",
                       scope=["."], expires_at=past.isoformat())
        with patch.object(child_session, "PENDING_ROOT", pending_root):
            timed_out = expire_children(self.parent, now=datetime(2026, 12, 2, tzinfo=timezone.utc))
        self.assertEqual(timed_out, ["pending-child"])
        self.assertFalse(pending.exists())
        state = json.loads((self.parent / "state.json").read_text())
        self.assertEqual(state["child_sessions"][0]["status"], "timed_out")
        self.assertEqual(incomplete_children(self.parent), [])

    def test_timed_out_child_cannot_handoff_existing_pass(self):
        command = [sys.executable, "-c", "pass"]
        self.prepare_handoff_child({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "first", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command, "criterion_ids": ["AC1"]}],
        })
        result = run_script("validator_runner.py", None, "--session-dir", str(self.child),
                            "--validator-id", "unit", "--criterion-id", "AC1", "--", *command,
                            cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        state_path = self.parent / "state.json"
        state = json.loads(state_path.read_text())
        state["child_sessions"][0]["expires_at"] = "2026-12-01T00:00:00+00:00"
        state_path.write_text(json.dumps(state))
        expire_children(self.parent, now=datetime(2026, 12, 2, tzinfo=timezone.utc))
        with self.assertRaisesRegex(ValueError, "not registered"):
            complete_child_handoff(self.parent, self.child)
        self.assertFalse((self.parent / "evidence.jsonl").exists())

    def test_handoff_rejects_forged_child_evidence(self):
        self.prepare_handoff_child({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "first"}],
        })
        (self.child / "evidence.jsonl").write_text(json.dumps(validator_entry(["AC1"])) + "\n")
        with self.assertRaisesRegex(ValueError, "child evidence chain invalid"):
            complete_child_handoff(self.parent, self.child, ["AC1"])
        self.assertEqual(incomplete_children(self.parent), ["child"])

    def test_handoff_unregistered_child_denied(self):
        (self.child / "contract.json").write_text(json.dumps({
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "first"}],
        }))
        (self.child / "evidence.jsonl").write_text(json.dumps(validator_entry(["AC1"])) + "\n")
        with self.assertRaisesRegex(ValueError, "not registered"):
            complete_child_handoff(self.parent, self.child, ["AC1"])

    def test_handoff_cannot_credit_criteria_outside_delegation(self):
        command = [sys.executable, "-c", "pass"]
        contract = {
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [{"id": "AC1", "statement": "AC1", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": command,
                            "criterion_ids": ["AC1", "AC2"]}],
        }
        contract = self.prepare_handoff_child(contract)
        with patch.object(evidence_chain, "anchor_path", side_effect=lambda session:
                          self.root / "anchors" / (session.name + ".jsonl")):
            evidence_chain.append_evidence(self.child, {
                "source": "validator", "validator_id": "unit",
                "criterion_ids": ["AC1", "AC2"], "command": command,
                "command_sha256": evidence_chain.sha256(command),
                "verdict": "PASS", "evidence": "validator unit exited 0", "exit_code": 0,
                "contract_sha256": evidence_chain.sha256(contract), "contract_changed": False,
                "timed_out": False, "leftover_processes": False,
                "validation_start_head": None,
                "working_directory": str(self.root),
                "stdout_sha256": "0" * 64, "stderr_sha256": "0" * 64,
                "duration_ms": 0,
                "git_snapshot_status": "not_git", "working_tree_sha256": None,
                "source_snapshot_changed": None, "source_snapshot_incomplete": False,
            })
            complete_child_handoff(self.parent, self.child, ["AC1"])
            propagated = child_session.load_evidence(self.parent)
            states = criterion_states(PARENT, propagated)
            from jsonschema import Draft7Validator
            schema = json.loads((ROOT / "schemas/evidence.schema.json").read_text())
            for entry in propagated:
                Draft7Validator(schema).validate(entry)
            self.assertEqual(propagated[0]["criterion_ids"], ["AC1"])
        self.assertEqual(states["AC1"]["status"], "SUPPORTED")
        self.assertEqual(states["AC2"]["status"], "PENDING")


class ParentGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.temp.name)
        isolate_anchors(self, self.cwd)

    def tearDown(self):
        self.temp.cleanup()

    def init(self, contract, task_id="parent-task"):
        result = run_script(
            "init_session.py", None, "--task-id", task_id,
            "--contract-json", json.dumps(contract), cwd=self.cwd,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.cwd / json.loads(result.stdout)["session_dir"]

    def cover(self, session, criterion):
        result = run_script(
            "validator_runner.py", None, "--session-dir", str(session),
            "--validator-id", "unit", "--criterion-id", criterion,
            "--", sys.executable, "-c", "pass", cwd=self.cwd,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def contract(self, criteria):
        return {
            "mode": "implement", "objective": "x",
            "acceptance_criteria": [
                {"id": c, "statement": c, "validators": ["unit"]} for c in criteria
            ],
            "validators": [{
                "id": "unit",
                "command": [sys.executable, "-c", "pass"],
                "criterion_ids": criteria,
            }],
            "allowed_write_scope": ["."],
        }

    def test_gate_blocks_on_incomplete_child(self):
        session = self.init(self.contract(["AC1", "AC2"]))
        self.cover(session, "AC1")
        self.cover(session, "AC2")
        register_child(session, "child-a", ["AC1"])
        decision = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "continue")
        self.assertIn("child-a", decision["reason"])

    def test_concurrent_registrations_and_invocation_refresh_preserve_children(self):
        session = self.init(self.contract(["AC1"]))
        def register(index):
            register_child(session, f"child-{index}", ["AC1"])
        def refresh(_):
            result = run_script("post_invocation.py", {}, cwd=self.cwd)
            self.assertEqual(result.returncode, 0, result.stderr)
        with ThreadPoolExecutor(max_workers=20) as pool:
            jobs = [pool.submit(register, index) for index in range(40)]
            jobs += [pool.submit(refresh, index) for index in range(10)]
            for job in jobs:
                job.result()
        self.assertEqual(set(incomplete_children(session)), {f"child-{i}" for i in range(40)})
        decision = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "continue")
        self.assertIn("child session(s)", decision["reason"])

    def test_corrupt_child_session_state_cannot_allow_completion(self):
        session = self.init(self.contract(["AC1"]))
        self.cover(session, "AC1")
        state_path = session / "state.json"
        for broken in ('{"child_sessions": null}', '{"child_sessions": [{}]}', '{invalid'):
            with self.subTest(broken=broken):
                state_path.write_text(broken)
                decision = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
                self.assertEqual(decision["decision"], "continue")

    def test_gate_allows_after_handoff(self):
        session = self.init(self.contract(["AC1", "AC2"]))
        self.cover(session, "AC1")
        self.cover(session, "AC2")
        child_dir = session.parent / "child-a"
        child_dir.mkdir()
        child_contract = derive_child_contract(
            json.loads((session / "contract.json").read_text()),
            scope=["."], criteria=["AC1"], mode="implement",
            parent_session=session.name,
        )
        child_contract["validators"] = [{
            "id": "unit",
            "command": [sys.executable, "-c", "pass"],
            "criterion_ids": ["AC1"],
        }]
        child_contract["child_key"] = "pending-child"
        digest = child_session.authority_digest(child_contract)
        register_child(session, "pending-child", ["AC1"], authority=digest)
        child_session.claim_child(session, "pending-child", "child-a", ["AC1"], authority=digest)
        child_session._write_child_session(child_dir, child_contract,
                                           {"parent_session": session.name, "child_key": "pending-child"})
        self.cover(child_dir, "AC1")
        with patch.object(child_session, "SESSION_ROOT", session.parent):
            complete_child_handoff(session, child_dir, ["AC1"])
        decision = json.loads(run_script("stop_gate.py", {}, cwd=self.cwd).stdout)
        self.assertEqual(decision["decision"], "allow")

    def test_antigravity_system_message_transcript_claims_after_provisional_session_start(self):
        cmd = [sys.executable, "-c", "pass"]
        parent_contract = {
            "mode": "implement",
            "objective": "parent task",
            "allowed_write_scope": [str(self.cwd)],
            "acceptance_criteria": [{"id": "AC1", "statement": "pass", "validators": ["unit"]}],
            "validators": [{"id": "unit", "command": cmd, "criterion_ids": ["AC1"]}],
            "required_validators": ["unit"],
        }
        res = run_script(
            "init_session.py",
            None,
            "--task-id", "parent-live-shape",
            "--conversation-id", "parent-live-conv",
            "--contract-json", json.dumps(parent_contract),
            cwd=self.cwd,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        parent = self.cwd / json.loads(res.stdout)["session_dir"]

        spawn = {
            "conversationId": "parent-live-conv",
            "workspacePaths": [str(self.cwd)],
            "toolCall": {
                "name": "invoke_subagent",
                "args": {
                    "TypeName": "investigator",
                    "Role": "Read-only Investigator",
                    "Prompt": "Inspect repo safely",
                    "Model": "inherit",
                    "Workspace": "inherit",
                },
            },
        }
        pre_spawn = json.loads(run_script("pre_tool.py", spawn, cwd=self.cwd).stdout)
        self.assertEqual(pre_spawn["decision"], "allow")
        injected_prompt = pre_spawn["overwrite"]["Prompt"]

        transcript = self.cwd / "child_transcript.jsonl"
        transcript.write_text(
            json.dumps({"step_index": 0, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE",
                        "content": "SessionStart provisional"}) + "\n",
            encoding="utf-8",
        )
        child_base = {
            "conversationId": "child-live-conv",
            "workspacePaths": [str(self.cwd)],
            "transcriptPath": str(transcript),
        }
        # Simulate Antigravity running SessionStart before the [Message] prompt arrives.
        start = run_script("session_start.py", child_base, cwd=self.cwd)
        self.assertEqual(start.returncode, 0, start.stderr)

        # Now Antigravity delivers the subagent prompt as source=SYSTEM, type=SYSTEM_MESSAGE.
        with transcript.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "step_index": 1,
                "source": "SYSTEM",
                "type": "SYSTEM_MESSAGE",
                "content": (
                    "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n\n"
                    "<SYSTEM_MESSAGE>\n"
                    f"[Message] timestamp=2026-12-20T00:00:00Z sender=parent-live-conv priority=MESSAGE_PRIORITY_HIGH content={injected_prompt}\n"
                    "</SYSTEM_MESSAGE>"
                ),
            }) + "\n")

        # First child tool call claims the pending child and enforces read-only restriction.
        write_attempt = json.loads(run_script(
            "pre_tool.py",
            {**child_base, "stepIdx": 2, "toolCall": {"name": "write_to_file", "args": {"TargetFile": "evil.py"}}},
            cwd=self.cwd,
        ).stdout)
        self.assertEqual(write_attempt["decision"], "deny")

        from session_context import conversation_key
        child_key = conversation_key(child_base)
        assert child_key is not None
        child_dir = self.cwd / ".gravitas" / "sessions" / child_key
        child_contract = json.loads((child_dir / "contract.json").read_text(encoding="utf-8"))
        self.assertEqual(child_contract["parent_session"], parent.name)
        self.assertEqual(child_contract["mode"], "research")
        self.assertEqual(child_contract["allowed_write_scope"], [])
        self.assertFalse(list((self.cwd / ".gravitas" / "pending-children").glob("child-*.json")))

        # Child Stop hands off cleanly and marks parent child_sessions status complete.
        child_stop = json.loads(run_script("stop_gate.py", {**child_base, "fullyIdle": True}, cwd=self.cwd).stdout)
        self.assertEqual(child_stop, {"decision": "allow"})
        parent_state = json.loads((parent / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(parent_state["child_sessions"][0]["status"], "complete")


if __name__ == "__main__":
    unittest.main()
