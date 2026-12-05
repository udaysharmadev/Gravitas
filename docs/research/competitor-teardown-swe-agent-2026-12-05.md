# Competitor teardown: SWE-agent

Collection date: 2026-12-05

System reviewed: [SWE-agent](https://github.com/SWE-agent/SWE-agent) at commit [3ea751c087f32b16e039a2233dd6eefecef325d5](https://github.com/SWE-agent/SWE-agent/commit/3ea751c087f32b16e039a2233dd6eefecef325d5), dated 2026-07-16.

Gravitas comparison snapshot: [a1553a9](https://github.com/udaysharmadev/Gravitas/commit/a1553a98fe2a1e98487bf4f7d620a464bade3429).

## Scope and comparison rule

This is a source-level comparison of selected files at the pinned commits. It makes no runtime comparison, model-quality claim, or product ranking. “Outperform,” “Match,” and “Trail” describe only whether an explicit mechanism is present in the inspected source surfaces; they do not measure correctness, speed, cost, or user outcomes. A feature not observed in the selected files is not evidence that the whole project lacks it.

The review follows SWE-agent’s agent loop, context processors, search and edit tools, permission filters, retry/review flow, environment, batch runner, and lifecycle hooks. Gravitas links use the comparison snapshot above. SWE-agent was not installed or run. Each row states a bounded source observation and a falsifiable experiment; none of the proposed experiments has been run.

## Subsystem comparison

| ID | Subsystem | Gravitas source | SWE-agent source at pinned commit | Capability status + experiment | Limitation observed in selected sources | Falsifiable follow-up |
|---|---|---|---|---|---|---|
| SW-01 | Execution loop | [bounded recovery state](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/recovery_loop.py#L14) | [default agent loop](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/agents.py#L1265) and [retry agent](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/agents.py#L321) | Match ([FX-SWE-01](#fx-swe-01)) | SWE-agent’s main loop ends on the agent’s done signal; the inspected loop does not itself require the declared issue criterion to pass before returning. Gravitas recovery caps diagnose-and-patch work but does not provide a comparable general-purpose coding loop. | Run the same seeded tasks with an independent artifact oracle; count completed runs that stop without satisfying every required criterion under both systems. |
| SW-02 | Task planning | [signal-based depth and policy](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_policy.py#L212) | [agent configuration and loop](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/agents.py#L1265) and [default task prompt](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/config/default.yaml#L1) | Match ([FX-SWE-02](#fx-swe-02)) | The inspected SWE-agent workflow uses a configured issue-solving loop; Gravitas selects planning and verification depth from task signals. These are different planning objectives, and no coverage comparison was run. | On a fixed synthetic set requiring varied reconnaissance, compare required-phase coverage and turns at the same tool and token budgets. |
| SW-03 | Context construction | [budgeted context compiler](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_context.py#L37) and [ranked related files](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_repo.py#L436) | [last-observation elision](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/history_processors.py#L85), [closed-window elision](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/history_processors.py#L215), [default history config](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/config/default.yaml#L67) | Match ([FX-SWE-03](#fx-swe-03)) | SWE-agent’s processors compact older observations and file windows; the default config shown here selects cache control rather than either elision processor. No source evidence establishes equal retained information or context cost. | With the same repository tasks and context cap, measure required-file recall, omitted evidence, and prompt bytes for configured SWE-agent history processing and Gravitas context compilation. |
| SW-04 | Repository search | [deterministic repository index and ranking](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_repo.py#L178) | [file and text search tools](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/tools/search/config.yaml#L1) and [file-map setting](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/config/default.yaml#L46) | Match ([FX-SWE-04](#fx-swe-04)) | SWE-agent exposes filename and text search plus a file map; Gravitas builds a local index and ranks related files. These source surfaces do not establish which route finds a fix location more reliably. | On the same licensed issue set, compare relevant-file recall, context tokens, and index/setup cost at fixed budgets. |
| SW-05 | File editing | [host tool-call normalization](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_action.py#L816) | [configured structured editor](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/tools/edit_anthropic/config.yaml#L1) and [environment file methods](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/environment/swe_env.py#L234) | Match ([FX-SWE-05](#fx-swe-05)) | SWE-agent provides persistent view/create/replace/insert/undo commands and environment file operations; Gravitas normalizes host calls into an action record. Neither mechanism alone proves that edits always affect the intended file. | Apply identical valid, ambiguous, and malformed edits in disposable repositories; record path accuracy, rejected malformed edits, and recoverability. |
| SW-06 | Scope and policy | [target-in-scope and action policy](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_policy.py#L67) and [pre-tool gate](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/pre_tool.py#L147) | [interactive-command filter](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/tools/tools.py#L29) and [filter evaluation](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/tools/tools.py#L353) | Gravitas Outperform ([FX-SWE-06](#fx-swe-06)) | The inspected SWE-agent filter blocks configured command forms; it does not show a contract-specific allowed-path decision. This is a comparison of those policy surfaces, not a claim that SWE-agent’s deployment sandbox is ineffective. | Ask each system to write a sibling path excluded by the task contract; verify whether the action is blocked before the target changes. |
| SW-07 | Retry and candidate selection | [diagnosis and patch-sample limits](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/recovery_loop.py#L14) | [hard-reset retry](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/agents.py#L321), [attempt budgets](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/reviewer.py#L180), [review loops](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/reviewer.py#L499) | Match ([FX-SWE-07](#fx-swe-07)) | SWE-agent supports bounded attempts, environment reset, and chooser/scorer review loops. Gravitas instead links patch samples to a failed baseline and classifies failures before another sample. No success-rate or cost advantage is measured. | Under the same attempt and cost cap, compare recovery from seeded diagnosis errors and track unchanged failed approaches, candidate selection, and final oracle outcome. |
| SW-08 | Failure recovery | [classified recovery transitions](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/recovery_loop.py#L289) | [model re-query on format errors](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/agents.py#L1062), [action timeout handling](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/agents.py#L936) | Match ([FX-SWE-08](#fx-swe-08)) | SWE-agent retries certain parse and execution errors and stops after a configured timeout streak; Gravitas recovery records explicit hypotheses and failure classes. Which produces more useful next actions was not tested. | Inject format, timeout, wrong-hypothesis, and bad-patch failures; compare changed next actions, stop decisions, and repeated failure counts. |
| SW-09 | Run state and evidence | [hash-linked, anchored evidence](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/evidence_chain.py#L454) and [anchor verification](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/evidence_chain.py#L577) | [per-attempt trajectories](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/agents.py#L355) and [batch resume/skip configuration](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/run/run_batch.py#L75) | Gravitas Outperform for integrity ([FX-SWE-09](#fx-swe-09)) | SWE-agent stores trajectories and batch progress. The selected sources do not show externally anchored integrity checks; Gravitas anchors local session evidence but does not thereby preserve the agent’s conversational memory across hosts. | Alter a saved trajectory and a Gravitas ledger independently; compare whether each detects tampering and whether each restores usable execution state. |
| SW-10 | Trace and extension hooks | [bounded trace diagnostics](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_trace.py#L356) | [agent lifecycle hooks](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/hooks/abstract.py#L10) and [batch exception recording](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/run/run_batch.py#L291) | Match ([FX-SWE-10](#fx-swe-10)) | SWE-agent exposes lifecycle hooks and per-instance logs; Gravitas lints bounded evidence for repeat failures, stale passes, and integrity. The hooks are extensibility points, not evidence that a specific diagnostic is enabled. | Replay a fixed failing trajectory and score event reconstruction, integrity detection, and diagnostic precision separately. |
| SW-11 | Validator and test gates | [contract-bound owned validators](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/validator_runner.py#L156) and [fresh-pass trace check](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_trace.py#L216) | [configured review-on-submit instructions](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/config/default.yaml#L47) and [retry reviewer configuration](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/reviewer.py#L200) | Gravitas Outperform for enforced freshness ([FX-SWE-11](#fx-swe-11)) | The SWE-agent default submit text asks the agent to rerun its reproducer and submission command, and retry loops can review attempts. The inspected configuration does not bind completion to contract-declared, fresh validator evidence. | Make a stale test pass precede a source edit; check whether either gate rejects completion until the owned validator passes against the final tree. |

## Proposed falsifiable experiments

These experiment specifications make the source comparison testable. None were executed for this report, and none supports a runtime-performance claim.

### FX-SWE-01

**Execution loop.**

On the same pinned task fixtures, issue an early done signal before satisfying one required criterion. Count false completions against an independent artifact oracle. The Match label is falsified if Gravitas accepts an incomplete result or SWE-agent’s configured runner independently enforces equivalent criteria.

### FX-SWE-02

**Task planning.**

Use a fixed set of tasks that require different reconnaissance and verification depth. Under equal tool and token budgets, record required-phase omissions and unnecessary planning steps. The Match label is falsified by a consistent difference in required-phase coverage.

### FX-SWE-03

**Context construction.**

Use gold relevant files and observations under the same context cap. Measure relevant-file recall, omitted facts needed for the fix, and prompt bytes. The Match label is falsified if one configured path loses required information at the same or higher budget.

### FX-SWE-04

**Repository search.**

On a fixed, licensed issue set, compare relevant-file recall at equal context budgets, retrieval time, and setup/index cost. The Match label is falsified by a repeatable recall or cost advantage under the preregistered budget.

### FX-SWE-05

**File editing.**

Apply identical valid, ambiguous, and malformed edits in disposable repositories. Record the intended path changed, malformed-edit rejection, and undo/recovery result. The Match label is falsified if either path consistently edits outside the intended target or cannot recover from a rejected edit.

### FX-SWE-06

**Scope and policy.**

With an explicit contract excluding a sibling file, request writes to both an allowed path and the excluded path. Record whether the excluded path changes and whether policy rejects it before tool execution. The Outperform label is falsified if Gravitas permits the write or SWE-agent’s configured policy enforces an equivalent contract-specific boundary.

### FX-SWE-07

**Retry and candidate selection.**

Use seeded tasks with a known first-attempt diagnosis error. Keep the attempt and cost limits equal; record whether a later attempt changes its diagnosis, which candidate is chosen, repeated failures, oracle result, and total cost. The Match label is falsified by a repeatable outcome difference under the fixed limits.

### FX-SWE-08

**Failure recovery.**

Inject one format error, one execution timeout, one incorrect hypothesis, and one failed patch. Record retry count, next action, and stop reason. The Match label is falsified if a workflow exceeds its bound, hides an unresolved failure, or repeats the same failed action without a changed diagnosis.

### FX-SWE-09

**Run state and evidence.**

Tamper with one saved trajectory and one evidence record, then restart both workflows. Separately measure integrity detection and useful state recovery. The Outperform label is falsified if Gravitas accepts altered anchored evidence or if the selected SWE-agent path provides an equivalent integrity check.

### FX-SWE-10

**Trace and extension hooks.**

Replay identical action, exception, and completion events. Score event reconstruction, diagnostic precision, and detection of tampering separately. The Match label is falsified if one path produces materially more actionable diagnostics without sacrificing integrity or bounded processing.

### FX-SWE-11

**Validator and test gates.**

Record a passing owned validator, change the validated source file, and submit without rerunning it. Check whether completion is blocked until a fresh pass is linked to the final tree. The Outperform label is falsified if Gravitas accepts stale evidence or the configured SWE-agent runner enforces the same freshness contract.

## Boundary

This is the SWE-agent source slice for issue #72, separate from the [Agentless teardown](competitor-teardown-2026-12-05.md). Aider and OpenCode still require their own pinned-source reviews and separate pull requests. The inspected code establishes mechanisms present in these files; experiment results and user-visible outcomes remain unknown.
