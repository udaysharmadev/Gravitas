# Rule Precedence Register

This register audits the operational rules in `skills/gravitas/SKILL.md` and
`skills/gravitas-highstakes/SKILL.md` against the current runtime and tests. A
rule marked enforced applies only when the host delivers the relevant action
or lifecycle event to GRAVITAS. Hooks are workflow controls, not operating
system containment.

## Buckets

| Bucket | Meaning |
|---|---|
| A — hook/runtime-enforced | A host hook or a shared runtime boundary checks the relevant action, persisted record, or completion event. Its coverage and host limits are stated in the row. |
| B — machine-checkable, not enforced | The rule has a deterministic representation or observable input, but GRAVITAS does not yet require or check it at the relevant boundary. |
| C — judgment-only | The rule depends on task interpretation, quality, or intent that has no dependable deterministic signal. Keep it as guidance and mark any decision record as supporting context. |

## Core skill

| Rule | Bucket | Current enforcement or evidence |
|---|---|---|
| Append only evidence that matches `schemas/evidence.schema.json`. | A | The shared `append_evidence` boundary validates every new, hash-linked record before writing it. Hook, CLI, validator, and reproducer callers use this boundary. See `tests/test_runtime.py::test_evidence_append_enforces_schema_without_skill_rule_text`. |
| Report what happened, not what was intended. | B | `gravitas proof` computes a structured evidence status. The host does not validate the agent's final free-form response against that receipt. |
| Keep answer/research/plan/review modes read-only and implementation writes scoped. | A | The policy engine denies writes in read-only modes and checks declared write scope for observable paths. See `tests/test_policy.py::test_write_denied_in_read_only_modes`, `tests/test_runtime.py::test_scope_uses_path_boundaries`, and `docs/hosts.md`. |
| Require a user checkpoint for migration-mode work. | B | Destructive actions request host confirmation, but the `migration` mode itself does not establish a checkpoint for every scoped edit. |
| Read an existing target before mutating it. | A | `pre_tool.py` checks session read records and current content hashes for host-visible file writes. Coverage is limited to actions the host sends through the hook. See `tests/test_runtime.py::test_existing_write_without_session_is_denied` and `::test_absolute_read_allows_relative_write_and_new_file`. |
| Keep writes inside `allowed_write_scope`. | A | `gravitas_policy.evaluate_action` checks named writes and shell paths the runtime can enumerate. It cannot contain arbitrary subprocess side effects. See `tests/test_runtime.py::test_scope_uses_path_boundaries`, `tests/test_policy.py::test_forbidden_scope_denies_shell_redirect`, and `docs/hosts.md`. |
| Require fresh, owned validator evidence for completion. | A | The Stop gate verifies the contract, validator identity, freshness, and unresolved failures before allowing completion. See `tests/test_runtime.py::test_stop_gate_rejects_missing_evidence_for_criteria`, `tests/test_runtime.py::test_stop_gate_rejects_forged_validator_command`, and `tests/test_verification.py::test_stale_validator_evidence_blocks_gate`. |
| Do not exact-retry a failed action without a material change. | A | `pre_tool.py` compares the action fingerprint with active session failures and denies an exact match. A resolution record can re-arm the action under the documented re-verification conditions. See `tests/test_v5_round2.py::test_unresolved_failure_still_bans`, `::test_resolved_failure_rearms_exact_action`, and `::test_resolved_failure_blocks_completion_until_reread_and_fresh_pass`. |
| Satisfy the task contract's acceptance criteria and required validators. | A | Contract validation and the Stop gate enforce the declared criteria and validators. The gate proves only the contract that was declared. See `tests/test_runtime.py::test_stop_gate_rejects_contract_without_acceptance_criteria` and `::test_failed_required_validator_blocks_stop`. |
| Mark claims that cannot be verified as uncertain. | B | `gravitas explain --json` and `gravitas proof --json` expose criterion and receipt states, including incomplete or unverified outcomes. There is no final-response linter that binds natural-language claims to those states. |
| Emit a planning-policy record before risky or multi-file work. | B | `gravitas decide` emits machine-readable levels and reason codes, covered by `tests/test_policy.py::test_decide_command_emits_record`. The hook does not require a decision record before the first mutation. |
| Emit policy decisions with a schema-constrained shape. | A | `decide` and `policy_record_for_contract` validate returned records against `schemas/policy-decision.schema.json`. See `tests/test_policy.py::test_generated_decision_records_match_published_schema` and `::test_policy_record_schema_enforcement_survives_rule_removal`. |
| Validate every completion receipt against `schemas/completion-receipt.schema.json` before exporting or verifying it. | A | `build_receipt` validates exports and `verify_receipt` rejects invalid structures before digest comparison. See `tests/test_proof.py::test_schema_enforcement_survives_skill_rule_removal`. |
| Store policy decisions in session state before non-trivial work. | B | The API returns a validated record, but the runtime does not persist or require it before the first mutation. |
| Do not store hidden reasoning in arbitrary text or artifacts. | C | The append boundary rejects undeclared fields such as `reasoning`, but valid free-form fields can still contain text whose intent cannot be inferred reliably. This structural check does not inspect or certify prose. |
| Emit a decision record before non-trivial actions. | B | The skill gives a checkable format, but no hook requires or validates that record before an action. |
| Include action, reason, evidence, risk, and contract permission in the decision record. | B | These fields have a defined shape in the skill example, but the runtime does not validate or require the record. |
| Choose verification depth using the verification hierarchy. | C | Validators and evidence are machine-checkable; deciding whether they adequately test a particular claim requires task-specific judgment. |
| Scale effort with task risk. | C | Risk assessment depends on scope, uncertainty, and potential impact that cannot be reduced to a stable rule for every task. |
| Use delegation deliberately. | B | `gravitas decide` can emit a delegation recommendation, but no host checks whether actual delegation matches it. Deciding whether a reviewer will help still requires judgment. |
| Give child agents only the context and write scope they need. | B | Child contracts and handoffs have structural validation in `child_session.py` and `tests/test_child_session.py`; other delegation paths do not share that boundary. |
| Do not assume a child agent inherits the parent's restrictions. | B | Child authority can be declared and checked for supported host sessions; the runtime cannot check restrictions in an unrelated agent host. |
| Use the prescribed response sections for each non-trivial response. | B | The output shape is mechanically checkable, but no host observes or validates ordinary final prose. |
| End each verification report with an explicit `VERDICT: PASS` or `VERDICT: FAIL`. | B | The exact text is checkable, but ordinary final responses are not linted by a host. |

## Highstakes skill

| Rule | Bucket | Current enforcement or evidence |
|---|---|---|
| Classify the action, state the plan, and name a concrete risk before acting. | B | These fields are checkable when supplied, but the runtime has no common high-stakes declaration that must precede an action. |
| Run an adversarial critique of the plan. | C | The existence of a critique could be checked; its independence and quality cannot be determined reliably from a string. |
| Run a declared dry-run command before a high-stakes action. | B | A declared dry-run command is checkable, but the runtime does not require it. |
| Decide whether a dry run exists and covers the change. | C | Tool support and coverage depend on the specific operation. |
| Require host confirmation for destructive operations. | A | The action policy returns `force_ask` (`tests/test_runtime.py::test_destructive_command_requires_confirmation`). |
| Wait for explicit confirmation before other high-stakes changes. | B | Security or production-configuration edits are not uniformly classified or checkpointed by the runtime. |
| Execute only the confirmed plan and verify after each step. | B | Scope and destructive checks apply per visible action, but the runtime does not bind each action to an approved plan step. |
| Stop if a dry run or verification fails, the plan must change, or the user asks to stop. | B | Test exit codes and user messages are observable, but no shared high-stakes state machine governs every host action. |
| Run fresh declared validators before completion. | A | The Stop gate rejects missing or stale results for required validators. |
| Re-read each changed file after execution. | B | A distinct post-edit read of every changed file is not required by the Stop gate. |

## Migration candidates

Related completed work includes #58 reproducer binding and #80 re-verification
after failure resolution. #65 remains an OpenCode host-observability gap; see
the [host limits](hosts.md).

Evidence-ledger writes, policy-decision output shapes, and evidence-bound
completion receipts now use published schemas at their runtime boundaries.
Policy records are still not required to be persisted before an action. These
checks can tighten machine-generated artifacts; they cannot certify the truth
of arbitrary final prose or detect hidden reasoning in arbitrary text. Each
migration requires a regression test and a remove-the-rule-text spot check
before it is counted complete.

## Remove-the-text spot check

For each migrated rule, run the same task fixture twice with the same contract
and runtime: once with the rule present in the temporary skill copy, and once
with that rule removed from the copy. Compare the hook or CLI decision and its
evidence. The enforced result must persist when the prose is absent. Record the
task, removed text, expected result, and observed output in the migration's
test or verification note. This is a bounded compliance check for that rule;
it does not establish general model obedience.
