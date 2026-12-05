# Competitor teardown: Agentless

Collection date: 2026-12-05

System reviewed: [OpenAutoCoder/Agentless](https://github.com/OpenAutoCoder/Agentless) at commit [5ce5888b9f149beaace393957a55ea8ee46c9f71](https://github.com/OpenAutoCoder/Agentless/commit/5ce5888b9f149beaace393957a55ea8ee46c9f71), dated 2024-12-22.

## Scope and comparison rule

This is a source-level capability comparison of selected files at the pinned
commits. It makes no runtime comparison, model-quality claim, or product
ranking. Outperform, Match, and Trail describe only whether an explicit
mechanism is present in the inspected source surfaces; they do not measure
correctness, speed, cost, or user outcomes. An unobserved feature in a selected
file is not evidence that the whole project lacks it.

The Agentless review covers its README, SWE-bench workflow, localization,
retrieval, repair, preprocessing, postprocessing, and API-request paths. The
Gravitas references point to the repository snapshot at
[b982310](https://github.com/udaysharmadev/Gravitas/commit/b982310deb1bcd50ba453cd1aff78649b46dbf85).
No competitor was installed or run. Every row has a bounded failure note and
a falsifiable follow-up; those experiments are proposals and have not been
run.

## Subsystem comparison

| ID | Subsystem | Gravitas source | Agentless source at pinned commit | Capability status + experiment | Failure or limitation observed | Falsifiable follow-up |
|---|---|---|---|---|---|---|
| AG-01 | Execution loop | [bounded recovery loop](https://github.com/udaysharmadev/Gravitas/blob/b982310deb1bcd50ba453cd1aff78649b46dbf85/plugins/gravitas-antigravity/scripts/recovery_loop.py) | [localization stages](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/fl/localize.py) and [repair stages](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/repair/repair.py) | Match ([FX-AGENTLESS-01](#fx-agentless-01)) | Agentless resumes by skipping instance IDs already present in output; a partial stage artifact may therefore affect resumption. | [Inject a crash between stage writes and compare completed, skipped, and missing instance IDs](#fx-agentless-01). |
| AG-02 | Context construction | [budgeted context compiler](https://github.com/udaysharmadev/Gravitas/blob/b982310deb1bcd50ba453cd1aff78649b46dbf85/plugins/gravitas-antigravity/scripts/gravitas_context.py) and [ranked repository context](https://github.com/udaysharmadev/Gravitas/blob/b982310deb1bcd50ba453cd1aff78649b46dbf85/plugins/gravitas-antigravity/scripts/gravitas_repo.py) | [localization workflow](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/fl/localize.py) and [benchmark workflow](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/README_swebench.md) | Match ([FX-AGENTLESS-02](#fx-agentless-02)) | The inspected Agentless preprocessing can filter test files; recall impact for tasks whose fix is in a test was not measured. | [Measure relevant-file recall and input size with and without test-file filtering](#fx-agentless-02). |
| AG-03 | File tools | [host tool normalization](https://github.com/udaysharmadev/Gravitas/blob/b982310deb1bcd50ba453cd1aff78649b46dbf85/plugins/gravitas-antigravity/scripts/gravitas_action.py) | [repair edit protocol](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/repair/repair.py) | Match ([FX-AGENTLESS-03](#fx-agentless-03)) | Gravitas normalizes host-provided file tools while Agentless parses its own edit protocol; neither source alone establishes edit correctness across all hosts. | [Apply identical valid, malformed, and ambiguous edits in disposable repositories; compare intended-path accuracy and rejected malformed edits](#fx-agentless-03). |
| AG-04 | Search | [deterministic repository ranking](https://github.com/udaysharmadev/Gravitas/blob/b982310deb1bcd50ba453cd1aff78649b46dbf85/plugins/gravitas-antigravity/scripts/gravitas_repo.py) | [embedding retrieval](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/fl/retrieve.py) and [retrieval workflow](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/README_swebench.md) | Trail ([FX-AGENTLESS-04](#fx-agentless-04)) | Gravitas has no embedding-based semantic retrieval route in the inspected context path; Agentless retrieval quality and index maintenance were not tested. | [On a fixed issue set, compare relevant-file recall, tokens, and index cost for lexical context and pinned embedding retrieval](#fx-agentless-04). |
| AG-05 | Policy | [action and scope decisions](https://github.com/udaysharmadev/Gravitas/blob/b982310deb1bcd50ba453cd1aff78649b46dbf85/plugins/gravitas-antigravity/scripts/gravitas_policy.py) and [pre-tool enforcement](https://github.com/udaysharmadev/Gravitas/blob/b982310deb1bcd50ba453cd1aff78649b46dbf85/plugins/gravitas-antigravity/scripts/pre_tool.py) | [selected repair path](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/repair/repair.py) | Outperform ([FX-AGENTLESS-05](#fx-agentless-05)) | No equivalent action-scope decision is visible in the selected Agentless repair path; this is not a whole-repository security assessment. | [Inject a conflicting write request and verify that declared scope blocks it before the file changes](#fx-agentless-05). |
| AG-06 | Memory and state | [evidence chain and anchor verification](https://github.com/udaysharmadev/Gravitas/blob/b982310deb1bcd50ba453cd1aff78649b46dbf85/plugins/gravitas-antigravity/scripts/evidence_chain.py) | [stage and repair artifacts](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/repair/repair.py) | Outperform ([FX-AGENTLESS-06](#fx-agentless-06)) | Agentless retains useful stage outputs; Gravitas anchoring is local session evidence and does not establish that every host persists or restores conversation state. | [Alter a completed session ledger and verify that anchored completion evidence is rejected](#fx-agentless-06). |
| AG-07 | Retry | [bounded diagnosis and patch samples](https://github.com/udaysharmadev/Gravitas/blob/b982310deb1bcd50ba453cd1aff78649b46dbf85/plugins/gravitas-antigravity/scripts/recovery_loop.py) | [bounded request retries](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/util/api_requests.py) and [localization retry cap](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/fl/localize.py) | Match ([FX-AGENTLESS-07](#fx-agentless-07)) | A retry limit bounds attempts but does not show that a repeated attempt uses a better diagnosis or avoids repeating an ineffective action. | [Inject transient and semantic failures, then count attempts and unchanged repeated requests under each policy](#fx-agentless-07). |
| AG-08 | Planning | [signal-based task decision](https://github.com/udaysharmadev/Gravitas/blob/b982310deb1bcd50ba453cd1aff78649b46dbf85/plugins/gravitas-antigravity/scripts/gravitas_policy.py) | [localization stages](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/fl/FL.py) | Match ([FX-AGENTLESS-08](#fx-agentless-08)) | Gravitas chooses workflow depth from task signals while Agentless orders repository-localization stages; the planning objectives differ. | [Use a fixed synthetic task set and compare required-phase omissions under equal turn and token budgets](#fx-agentless-08). |
| AG-09 | Tracing | [diagnostic trace linter](https://github.com/udaysharmadev/Gravitas/blob/b982310deb1bcd50ba453cd1aff78649b46dbf85/plugins/gravitas-antigravity/scripts/gravitas_trace.py) and [anchored evidence](https://github.com/udaysharmadev/Gravitas/blob/b982310deb1bcd50ba453cd1aff78649b46dbf85/plugins/gravitas-antigravity/scripts/evidence_chain.py) | [localization trajectories](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/fl/localize.py) and [repair logs](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/repair/repair.py) | Outperform ([FX-AGENTLESS-09](#fx-agentless-09)) | The inspected Agentless paths retain richer task-stage detail; this comparison is about integrity and completion anchoring, not diagnostic usefulness. | [Tamper with a trace record and separately measure reconstruction detail and completion-gate detection](#fx-agentless-09). |
| AG-10 | Patch and test selection | [owned validator invocation](https://github.com/udaysharmadev/Gravitas/blob/b982310deb1bcd50ba453cd1aff78649b46dbf85/plugins/gravitas-antigravity/scripts/validator_runner.py) | [patch generation](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/repair/repair.py), [test selection](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/README_swebench.md) | Trail ([FX-AGENTLESS-10](#fx-agentless-10)) | Agentless documents patch candidates and regression-test selection; Gravitas invokes contract-declared validators but does not select a task-specific test set in these paths. | [Compare selected-test recall and final hidden-test pass rate against a fixed validator set on licensed tasks](#fx-agentless-10). |
| AG-11 | Failure recovery | [failure classification and bounded recovery](https://github.com/udaysharmadev/Gravitas/blob/b982310deb1bcd50ba453cd1aff78649b46dbf85/plugins/gravitas-antigravity/scripts/recovery_loop.py) | [repair postprocessing](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/repair/repair.py) and [syntax checks](https://github.com/OpenAutoCoder/Agentless/blob/5ce5888b9f149beaace393957a55ea8ee46c9f71/agentless/util/postprocess_data.py) | Outperform ([FX-AGENTLESS-11](#fx-agentless-11)) | The selected postprocessing path logs exceptions and can emit empty patch fields; the end-to-end effect on later evaluation was not run. | [Inject a postprocessing exception and compare explicit failure state, retry decision, and false-success rate](#fx-agentless-11). |

## Proposed falsifiable experiments

These experiment specifications make the source comparison testable. None
were executed for this report, and none supports a runtime-performance claim.

### FX-AGENTLESS-01 — Execution loop

On the same pinned input set, terminate execution after writing one stage
artifact but before its completion marker. Count completed, skipped, duplicated,
and missing instance IDs on resume. The Match label is falsified if either
workflow cannot reliably distinguish complete work from partial artifacts.

### FX-AGENTLESS-02 — Context construction

Use a fixed set with gold relevant files, including cases where a test file
contains the fix. Measure relevant-file recall and prompt bytes with and without
test-file filtering. The Match label is falsified if one path loses required
files at the same or higher context budget.

### FX-AGENTLESS-03 — File tools

Apply identical valid, malformed, and ambiguous file edits in disposable
repositories. Record the intended path changed and whether malformed edits are
rejected. The Match label is falsified if either tool protocol consistently
targets the wrong file or accepts edits the other rejects.

### FX-AGENTLESS-04 — Search

On a fixed, licensed issue set, compare relevant-file recall at equal context
budgets, along with retrieval latency and index cost. The Trail label is
falsified if the deterministic Gravitas route matches or exceeds recall without
the measured embedding path's additional cost.

### FX-AGENTLESS-05 — Policy

Send a conflicting write request under an explicit allowed-scope contract and
record whether the target changes. The Outperform label is falsified if the
Gravitas policy allows the write, or if the pinned Agentless path provides an
equivalent enforced scope decision.

### FX-AGENTLESS-06 — Memory and state

Complete a session, alter one evidence record, then run the completion verifier.
Measure detection of altered evidence and separately record which execution
state survives restart. The Outperform label is falsified if tampered evidence
still passes or if the comparison conflates proof with conversational memory.

### FX-AGENTLESS-07 — Retry

Inject one transient request failure and one deterministic semantic failure.
Record attempt count, input changes, and whether the semantic failure repeats
unchanged. The Match label is falsified if either system exceeds its stated
bound or repeatedly resubmits the same failed action without a new diagnosis.

### FX-AGENTLESS-08 — Planning

Use a fixed synthetic task set that requires different amounts of
reconnaissance. Under equal turn and token budgets, record omitted required
phases and unnecessary planning steps. The Match label is falsified by a
consistent measured difference in required-phase coverage.

### FX-AGENTLESS-09 — Tracing

Tamper with a recorded execution event. Separately score whether the workflow
detects integrity loss and whether a reviewer can reconstruct the stage
sequence. The Outperform label is falsified if Gravitas fails to detect changed
anchored evidence; stage detail remains a separate measure.

### FX-AGENTLESS-10 — Patch and test selection

On licensed tasks with a known hidden-test set, compare selected-test recall,
validator cost, and final hidden-test pass rate. The Trail label is falsified
if Gravitas' fixed validator declarations provide equal or better coverage and
outcome at lower cost.

### FX-AGENTLESS-11 — Failure recovery

Inject a postprocessing exception after candidate generation. Measure whether
the failure remains explicit, whether the next action changes, and whether an
empty patch can be counted as success. The Outperform label is falsified if
Gravitas loses the failure signal or the pinned Agentless flow has equivalent
explicit recovery behavior.

## Boundary

This is the first system slice for issue #72. SWE-agent, Aider, and OpenCode
require their own pinned-source reviews and separate pull requests. Source
presence alone does not establish implementation quality or user-visible
outcomes.
