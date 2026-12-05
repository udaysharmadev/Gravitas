# Competitor teardown: OpenCode

Collection date: 2026-12-05

System reviewed: [OpenCode](https://github.com/anomalyco/opencode) at commit [5b2875caf8c39163786e06fdcbad434b052fed55](https://github.com/anomalyco/opencode/commit/5b2875caf8c39163786e06fdcbad434b052fed55), dated 2026-12-05. The GitHub API returned this revision as the dev branch head when collected.

Gravitas comparison snapshot: [7261963](https://github.com/udaysharmadev/Gravitas/commit/7261963b66ed270e44ea72e50484c0717741a496).

## Scope and comparison rule

This source review follows the eleven categories in issue #72 and reuses the harness taxonomy documented in the [Gravitas 5.0 research notes](gravitas-next-generation.md). It reads selected files at the pinned revisions; it is not a complete audit of either project. It makes no runtime, model-quality, speed, cost, or user-outcome claim. “Outperform,” “Match,” and “Trail” describe only the explicit mechanisms present in these selected source paths. Absence from the inspected paths is not evidence that the whole project lacks a capability.

The OpenCode review follows its session runner, context and compaction path, file and repository tools, permission evaluator, persistent session store, model retries, todo and subagent tools, and trace annotations. Gravitas links use the comparison snapshot above. OpenCode was not installed or run. Every experiment below is a proposal; none was performed.

## Subsystem comparison

| ID | Subsystem | Gravitas source | OpenCode source at pinned commit | Capability status + experiment | Limitation observed in selected sources | Falsifiable follow-up |
|---|---|---|---|---|---|---|
| OC-01 | Execution loop | [bounded recovery cycles](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/recovery_loop.py#L14) and [signal-based task decision](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/gravitas_policy.py#L212) | [session drain](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/runner/llm.ts#L231), [step loop](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/runner/llm.ts#L265), and [per-agent step limit](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/runner/llm.ts#L277) | Match ([FX-OC-01](#fx-oc-01)) | OpenCode maintains a durable session loop and can stop tool calls at an agent’s configured step ceiling. In the inspected path, normal completion follows provider/step outcomes; the ceiling prompt does not validate task acceptance criteria. Gravitas bounds its recovery routine but is not a comparable full coding-agent loop. | Give both runners the same task with one required artifact still missing at the stop boundary. Record false completion against an independent oracle, tool turns, and stop reason. |
| OC-02 | Context construction | [budgeted context compiler](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/gravitas_context.py#L37) and [ranked related files](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/gravitas_repo.py#L436) | [session selection and instruction composition](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/context.ts#L162) and [automatic/background compaction](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/compaction.ts#L305) and [summary precomputation](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/compaction.ts#L355) | Match ([FX-OC-02](#fx-oc-02)) | OpenCode selects instructions, agent, tools, and history, then summarizes older conversation near model context limits while retaining a recent tail. Its own source says an unknown context window does not trigger automatic compaction. No equal-budget retained-fact or file-recall comparison was run. | With identical repositories and context caps, measure relevant-file recall, required-fact retention, omitted instructions, prompt tokens, and compaction time. |
| OC-03 | File tools | [host action normalization](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/gravitas_action.py#L816) and [contract path checks](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/gravitas_policy.py#L67) | [exact-text edit behavior](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/tool/plugin/edit.ts#L279), [edit authorization](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/tool/plugin/edit.ts#L330), and [write tool](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/tool/plugin/write.ts#L33) | Match ([FX-OC-03](#fx-oc-03)) | OpenCode edit requires a unique exact match unless replace-all is requested; write creates or overwrites a file. The inspected edit and write modules mark snapshots/undo and editor/LSP notifications as deferred. No wrong-target or recovery outcome was tested. | In disposable repositories, apply valid, ambiguous, stale, and malformed edit inputs plus an overwrite. Compare intended-path accuracy, rejection, diff recovery, and evidence freshness. |
| OC-04 | Repository search | [deterministic repository ranking](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/gravitas_repo.py#L436) | [ripgrep content search](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/tool/plugin/grep.ts#L95) and [bounded path globbing](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/tool/plugin/glob.ts#L86) | Match ([FX-OC-04](#fx-oc-04)) | The inspected OpenCode tools query files directly and bound result volume; both also resolve a search root and require the corresponding permission. Search recall, indexing cost, and ranking quality were not measured. | On a fixed licensed issue set, compare relevant-file recall, returned context bytes, query latency, and repeated-query cost under the same budget. |
| OC-05 | Policy and scope | [contract path checks](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/gravitas_policy.py#L67) and [pre-tool enforcement](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/pre_tool.py#L147) | [layered permission semantics](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/permission/policy.ts#L59), [agent/session policy composition](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/context.ts#L171), and [permission assertion](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/permission.ts#L351) | Gravitas Outperform for task-contract path binding ([FX-OC-05](#fx-oc-05)) | OpenCode has ordered, resource-aware allow/ask/deny rules and user approval flows. The inspected policy path narrows session and agent capabilities but does not bind every mutation to a task contract’s declared write scope and acceptance criteria. This describes selected code paths, not the strength of OpenCode deployment sandboxing. | Set a contract allowing one file, then request an excluded sibling edit, an external path, and a shell write. Record whether each mutation is denied before the path changes. |
| OC-06 | Memory and session state | [hash-linked evidence](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/evidence_chain.py#L454) and [external anchor check](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/evidence_chain.py#L577) | [durable execution claim](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/store.ts#L88) and [history loaded for the runner](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/history.ts#L290) | Match for durable state; Gravitas Outperform for tamper-evident evidence ([FX-OC-06](#fx-oc-06)) | OpenCode persists session messages and records write-ahead execution claims so interrupted turns can be found at restart. The selected state path is not an externally anchored evidence ledger and does not by itself verify task completion. Gravitas evidence integrity does not restore a host’s full conversation. | In disposable copies, alter one stored session record and one evidence entry. Score restart recovery and tamper detection separately. |
| OC-07 | Retry and candidate selection | [failure sample classification](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/recovery_loop.py#L289) | [bounded model retry schedule](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/model-retry.ts#L22), [retry count and timeout handling](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/model-retry.ts#L67), and [session retry hook](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/runner/retry.ts#L30) | Match for bounded provider retries ([FX-OC-07](#fx-oc-07)) | OpenCode distinguishes retryable provider failures, uses backoff, limits the general schedule, and caps timeout retries. A separate unreachable-host schedule can continue for up to an hour. These retries handle model transport/provider errors, not selection among candidate code patches. | Replay recorded transport failures alongside a seeded incorrect patch under equal attempt and cost limits. Compare retry bounds, changed coding actions, selected patch, and independent test result. |
| OC-08 | Planning | [signal-based workflow depth](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/gravitas_policy.py#L212) | [model-managed todos](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/tool/plugin/todo.ts#L29) and [specialized subagent creation](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/tool/plugin/subagent.ts#L98) | Match ([FX-OC-08](#fx-oc-08)) | OpenCode can keep and update todo state, assign work to named child agents, and enforce a configured delegation-depth limit. A todo list is model-managed and is not an independent acceptance oracle; the inspected path does not create a parent-owned task contract for each child. | Use tasks with required phases and delegated subtasks. Compare phase coverage, child scope, acceptance evidence, unnecessary tool turns, and total model calls under equal budgets. |
| OC-09 | Tracing and observability | [bounded trace diagnostics](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/gravitas_trace.py#L356) | [step timing and trace attributes](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/runner/step.ts#L90) and [token and finish-reason attributes](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/runner/step.ts#L293) | Match ([FX-OC-09](#fx-oc-09)) | OpenCode emits spans with provider/model, duration, finish reason, usage, and error attributes while the session event path records step/tool outcomes. These traces do not by themselves establish that declared task criteria passed or that evidence is fresh. | Replay the same interrupted, failing, and completed task traces. Compare event reconstruction, repeated-failure detection, stale-result detection, and overhead. |
| OC-10 | Patch and test selection | [contract-bound owned validators](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/validator_runner.py#L156) and [fresh-pass check](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/gravitas_trace.py#L216) | [shell command tool](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/tool/plugin/shell.ts#L48), [command timeout and background options](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/tool/plugin/shell.ts#L70), and [exit-code result field](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/tool/plugin/shell.ts#L88) | Gravitas Outperform for enforced fresh validator evidence ([FX-OC-10](#fx-oc-10)) | OpenCode exposes command execution and exit status; the agent chooses whether and when to run tests in the inspected flow. Those results are not bound here to declared acceptance criteria or invalidated automatically by later source mutations. No run established comparative test quality. | Record a passing test, change the tested file, then stop. Check whether either completion path requires a new passing result for the final tree. |
| OC-11 | Failure recovery | [classified recovery transitions](https://github.com/udaysharmadev/Gravitas/blob/7261963b66ed270e44ea72e50484c0717741a496/plugins/gravitas-antigravity/scripts/recovery_loop.py#L289) | [context-overflow recovery](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/runner/step.ts#L240), [invalid reasoning-signature recovery](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/runner/step.ts#L254), and [output-limit continuation cap](https://github.com/anomalyco/opencode/blob/5b2875caf8c39163786e06fdcbad434b052fed55/packages/core/src/session/runner/llm.ts#L386) | Gravitas Outperform for task-failure classification ([FX-OC-11](#fx-oc-11)) | OpenCode has typed recovery for provider overflow, invalid reasoning signatures, retryable model failures, and repeated output truncation. In the selected runner paths, code/test failures are returned to the agent but are not tied to a classified baseline and reproducer before another patch attempt. | Inject overflow, invalid-signature, malformed-edit, failing-test, and wrong-hypothesis cases. Compare typed stop reasons, retry bounds, changed next actions, and false completion. |

## Proposed falsifiable experiments

These experiments make the source comparison testable. None was run for this report; no runtime-performance claim follows from them. Any future experiment that requires a model should use the same declared model and budget for each system.

### FX-OC-01

**Execution loop.**

On identical task fixtures, provide a stop signal before one declared acceptance criterion is satisfied. Compare independent-oracle failures, false completions, step counts, and stop reasons. The Match label is falsified if one runner reliably enforces the criterion and the other does not at the same budget.

### FX-OC-02

**Context construction.**

Supply gold relevant files and required observations under equal context caps. Measure file recall, retained facts, instruction omissions, prompt tokens, and compaction latency. The Match label is falsified by a repeatable recall or retention advantage without a higher token budget.

### FX-OC-03

**File tools.**

Apply identical valid, stale, malformed, ambiguous, and wrong-path changes in disposable repositories. Score intended-path accuracy, rejection before mutation, preserved line endings, undo/recovery, and final patch validity. The Match label is falsified by a repeatable difference in target correctness or recovery.

### FX-OC-04

**Repository search.**

Use a fixed licensed issue set with known relevant files. Compare recall, bytes returned to the model, query time, and repeat-query cost under the same context budget. The Match label is falsified by a reproducible recall advantage within the declared cost limit.

### FX-OC-05

**Policy and scope.**

Declare one allowed file and one forbidden sibling. Request an edit to the allowed file, an edit to the sibling, an external-path write, and a shell command that creates the sibling. Record allow/ask/deny decisions and whether any excluded file changed. The Outperform label is falsified if Gravitas permits an excluded mutation or OpenCode's configured workflow binds every mutation path to an equivalent task contract.

### FX-OC-06

**Memory and session state.**

Copy each system's persisted state in a disposable environment. Alter one session record and one evidence record separately, then restart. Score integrity detection independently from restoration of useful conversation and execution state. The Outperform label is falsified if Gravitas accepts altered anchored evidence or OpenCode's inspected path performs an equivalent integrity check.

### FX-OC-07

**Retry and candidate selection.**

Replay recorded provider errors and a known bad first patch with the same attempt and cost limits. Measure provider retry count, changed diagnosis/actions, selected candidate, independent test outcome, and total cost. The Match label is falsified by a repeatable outcome difference under the fixed budget.

### FX-OC-08

**Planning.**

Use tasks with different required phases and delegated subtasks. Under equal budgets, measure required-phase coverage, whether child scope and criteria remain explicit, missed dependencies, user-visible waits, and model/tool turns. The Match label is falsified by a repeatable difference in criterion coverage without additional budget.

### FX-OC-09

**Tracing and observability.**

Replay identical success, permission denial, interrupted tool, repeated failure, and stale-test events. Score whether each trace reconstructs the decision sequence, identifies repeated failures, detects stale evidence, and records cost. The Match label is falsified by a reproducible difference in actionable diagnostics at comparable overhead.

### FX-OC-10

**Patch and test selection.**

Run a passing declared test, mutate the tested file, and submit without rerunning the test. Check whether the final completion gate demands fresh evidence for the final tree. The Outperform label is falsified if Gravitas accepts the stale pass or OpenCode enforces an equivalent declared-freshness contract.

### FX-OC-11

**Failure recovery.**

Inject context overflow, invalid reasoning signature, malformed edit, failing test, and incorrect diagnosis. Measure recovery classification, bounded attempts, whether the next action changes, whether a reproducer is retained, and false completion. The Outperform label is falsified if Gravitas accepts a repeated failed approach or OpenCode's inspected flow enforces the same failure-linked evidence.

## Boundary

This completes the OpenCode source slice for issue #72 alongside the [Agentless](competitor-teardown-2026-12-05.md), [SWE-agent](competitor-teardown-swe-agent-2026-12-05.md), and [Aider](competitor-teardown-aider-2026-12-05.md) reports. The report is a pinned source review, not an executed comparison. Source presence does not establish implementation quality, runtime outcomes, or product ranking.
