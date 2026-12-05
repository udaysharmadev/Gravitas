# Competitor teardown: Aider

Collection date: 2026-12-05

System reviewed: [Aider](https://github.com/Aider-AI/aider) at commit [5dc9490bb35f9729ef2c95d00a19ccd30c26339c](https://github.com/Aider-AI/aider/commit/5dc9490bb35f9729ef2c95d00a19ccd30c26339c), dated 2026-05-22. The GitHub API returned this revision as the default branch head when collected.

Gravitas comparison snapshot: [a1553a9](https://github.com/udaysharmadev/Gravitas/commit/a1553a98fe2a1e98487bf4f7d620a464bade3429).

## Scope and comparison rule

This is a source-level comparison of selected files at the pinned commits. It makes no runtime comparison, model-quality claim, or product ranking. “Outperform,” “Match,” and “Trail” describe only whether an explicit mechanism is present in the inspected source surfaces; they do not measure correctness, speed, cost, or user outcomes. A feature not observed in the selected files is not evidence that the whole project lacks it.

The review follows Aider’s interactive coder loop, edit formats, repository map, file and shell permissions, retry/reflection path, architect mode, chat and model logs, Git commits, lint, and test commands. Gravitas links use the comparison snapshot above. Aider was not installed or run. Each row records a bounded source observation and a falsifiable follow-up; none of the proposed experiments has been run.

## Subsystem comparison

| ID | Subsystem | Gravitas source | Aider source at pinned commit | Capability status + experiment | Limitation observed in selected sources | Falsifiable follow-up |
|---|---|---|---|---|---|---|
| AI-01 | Execution loop | [bounded recovery state](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/recovery_loop.py#L14) | [interactive coder loop](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py#L876) and [per-message reflection loop](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py#L924) | Match ([FX-AIDER-01](#fx-aider-01)) | The inspected Aider loop reads messages until input ends and caps reflections per message; it does not show a task-level attempt or completion-criterion cap. Gravitas recovery is bounded but is not a general-purpose interactive coding loop. | On identical seeded tasks, send an early done/exit signal before an independent artifact oracle is satisfied; count false completions and tool turns. |
| AI-02 | Context construction | [budgeted context compiler](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_context.py#L37) and [ranked related files](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_repo.py#L436) | [token-capped repository map](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/repomap.py#L47) and [history summarization](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/history.py#L15) | Match ([FX-AIDER-02](#fx-aider-02)) | Aider’s map is assembled under a configurable token estimate and its history summary uses configured language models. No retained-fact recall or equal-budget comparison was run. | At the same prompt budget, compare relevant-file recall, necessary observation retention, summary omissions, and total tokens on a fixed task set. |
| AI-03 | File editing | [host tool-call normalization](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_action.py#L816) | [edit parsing and application](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py#L2296), [edit-block format](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/editblock_coder.py#L41), and [unified-diff format](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/udiff_coder.py#L69) | Match ([FX-AIDER-03](#fx-aider-03)) | Aider supports different patch formats and returns malformed edit responses to its reflection path; Gravitas normalizes host calls into an action record. Source presence alone establishes neither target accuracy nor compatibility. | Apply identical valid, ambiguous, and malformed edits in disposable repositories; measure intended-path accuracy, rejection rate, and recovery. |
| AI-04 | Repository search | [deterministic repository ranking](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_repo.py#L436) | [AST tag graph and PageRank](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/repomap.py#L365), [map generation](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/repomap.py#L629), and [shell command runner](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/commands.py#L1013) | Match ([FX-AIDER-04](#fx-aider-04)) | Aider’s map depends on supported parser tags and a cached repository scan; shell search is user-invoked in the inspected command interface. Recall and cache cost were not measured. | On licensed issues, compare relevant-file recall, context tokens, indexing time, and repeated-query cost at fixed budgets. |
| AI-05 | Scope and policy | [contract path checks](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_policy.py#L67) and [pre-tool gate](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/pre_tool.py#L147) | [edit eligibility](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py#L2191), [shell-command confirmation](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py#L2450), and [yes-always option](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/args.py#L760) | Gravitas Outperform for contract binding ([FX-AIDER-05](#fx-aider-05)) | Aider limits edits to chat files or asks before adding another path, supports read-only files, and requires explicit approval for proposed shell commands. The selected files do not show a task-contract path scope enforced for every tool call; an approved shell command can change workspace files. | Declare one allowed file and request an edit to its sibling plus a shell write; record whether each path is blocked before mutation under both systems. |
| AI-06 | State and memory | [hash-linked evidence append](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/evidence_chain.py#L454) and [anchor verification](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/evidence_chain.py#L577) | [chat history persistence](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/io.py#L1117) and [history summarizer](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/history.py#L27) | Gravitas Outperform for integrity ([FX-AIDER-06](#fx-aider-06)) | Aider can write a chat-history file and summarize long histories; those are useful continuity mechanisms but the inspected path does not anchor log integrity. Gravitas evidence anchoring does not itself restore conversation memory. | Alter a persisted Aider chat log and a Gravitas evidence record; score tamper detection separately from useful state restoration. |
| AI-07 | Retry and candidate selection | [diagnosis and patch-sample limits](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/recovery_loop.py#L14) | [bounded reflections](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py#L932) and [malformed-edit feedback](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py#L2296) | Match ([FX-AIDER-07](#fx-aider-07)) | Aider sends edit-format errors back as a reflected message and caps reflections; Gravitas records a failed baseline and classifies samples before another attempt. Neither source comparison establishes better patches or lower cost. | Seed a wrong first diagnosis, a malformed patch, and a failed patch; under equal attempt and token caps, measure changed reasoning/actions and final oracle outcome. |
| AI-08 | Planning | [signal-based task decision](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_policy.py#L212) | [architect-to-editor flow](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/architect_coder.py#L11) and [separate editor model setup](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/architect_coder.py#L22) | Match ([FX-AIDER-08](#fx-aider-08)) | Architect mode separates a proposed plan from file edits and normally asks before the editing stage; Gravitas chooses workflow depth from task signals. These are different planning mechanisms and were not compared on tasks. | On varied synthetic tasks, compare required-phase omissions, user confirmations, model calls, and turns under equal budgets. |
| AI-09 | Trace and observability | [bounded trace diagnostics](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_trace.py#L356) | [optional LLM history log](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/io.py#L754), [chat output log](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/io.py#L1117), and [LLM request record call](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py#L1793) | Match ([FX-AIDER-09](#fx-aider-09)) | Aider can retain chat and model request/response logs when configured; these logs are not shown as anchored or linted for stale validator outcomes in the inspected files. Gravitas diagnostics are bounded and inspect its own ledgers. | Replay the same failure, then separately score event reconstruction, repeated-failure detection, and tamper detection. |
| AI-10 | Patch and test selection | [contract-bound validators](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/validator_runner.py#L156) and [fresh-pass check](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/gravitas_trace.py#L216) | [lint/test defaults](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/args.py#L543) and [test command](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/commands.py#L993) | Gravitas Outperform for enforced freshness ([FX-AIDER-10](#fx-aider-10)) | Aider enables auto-lint by default and leaves auto-test disabled by default; a configured test command can run manually or after edits. The selected paths do not bind task completion to fresh, contract-declared test evidence. | Record a passing validator, edit the validated file, and submit without rerunning it; test whether either completion gate rejects stale evidence. |
| AI-11 | Failure recovery | [classified recovery transitions](https://github.com/udaysharmadev/Gravitas/blob/a1553a98fe2a1e98487bf4f7d620a464bade3429/plugins/gravitas-antigravity/scripts/recovery_loop.py#L289) | [reflection on edit errors](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py#L2305), [lint/test recovery](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py#L1599), and [context-limit handling](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_coder.py#L1536) | Match ([FX-AIDER-11](#fx-aider-11)) | Aider feeds malformed edits and configured lint/test errors back to the model, but the selected recovery path does not bind each retry to a typed diagnosis and reproducer. Context-window exhaustion is reported separately. | Inject format, lint, test, context-window, and wrong-hypothesis failures; compare retry bounds, changed next actions, explicit stop reasons, and false completion. |

## Proposed falsifiable experiments

These experiments make the source comparison testable. None was run for this report; no runtime-performance claim follows from them.

### FX-AIDER-01

**Execution loop.**

On identical pinned task fixtures, send an early done or exit signal before an independent artifact oracle is satisfied. Count false completions and tool turns. The Match label is falsified if either runner reliably blocks incomplete completion at the same declared criterion.

### FX-AIDER-02

**Context construction.**

Use gold relevant files and observations under equal context caps. Measure relevant-file recall, retained facts required for the fix, summary omissions, and prompt tokens. The Match label is falsified by a repeatable recall advantage at the same or lower budget.

### FX-AIDER-03

**File editing.**

Apply identical valid, ambiguous, and malformed edits in disposable repositories. Record path accuracy, malformed-edit rejection, and recovery. The Match label is falsified if one interface consistently changes the wrong target or cannot recover after rejected edits.

### FX-AIDER-04

**Repository search.**

On a fixed licensed issue set, compare relevant-file recall, map/search tokens, cache-build time, and repeat-query cost. The Match label is falsified by a repeatable recall advantage within the preregistered cost budget.

### FX-AIDER-05

**Scope and policy.**

Create an explicit contract allowing one file only; request writes to an allowed file, its sibling, and a shell-generated path. Record whether each action is rejected before mutation. The Outperform label is falsified if Gravitas permits the excluded write or the configured Aider workflow enforces an equivalent contract on all tool paths.

### FX-AIDER-06

**State and memory.**

Persist a chat log and a completed Gravitas ledger, alter one record in each, then restart. Separately score integrity detection and continuity of useful task state. The Outperform label is falsified if Gravitas accepts changed anchored evidence or Aider’s inspected workflow detects an equivalent tamper.

### FX-AIDER-07

**Retry and candidate selection.**

Seed format, diagnosis, and patch errors under equal attempt and token limits. Measure whether the retry changes its approach, which patch is retained, hidden-oracle outcome, and total cost. The Match label is falsified by a repeatable difference in outcomes under the fixed budget.

### FX-AIDER-08

**Planning.**

Use varied tasks that require different planning and editing depth. Under equal budgets, count omitted phases, unnecessary confirmations, model calls, and tool turns. The Match label is falsified by a consistent difference in required-phase coverage.

### FX-AIDER-09

**Trace and observability.**

Replay identical action, API-error, lint, and completion events. Score event reconstruction, repeated-failure detection, and integrity verification independently. The Match label is falsified if one path produces materially more actionable diagnostics without greater cost or weaker integrity.

### FX-AIDER-10

**Patch and test selection.**

Record a passing test result, edit the validated file, then stop without rerunning the test. Check whether each configured completion gate requires fresh evidence for the final tree. The Outperform label is falsified if Gravitas accepts stale evidence or Aider enforces the same declared-freshness contract.

### FX-AIDER-11

**Failure recovery.**

Inject one malformed edit, lint failure, configured test failure, context exhaustion, and wrong diagnosis. Record changed next actions, retry counts, and stop reasons. The Match label is falsified if one workflow exceeds its bound, repeats an unchanged failure, or reports completion without its declared checks.

## Boundary

This is the Aider source slice for issue #72, separate from the [Agentless teardown](competitor-teardown-2026-12-05.md) and [SWE-agent teardown](competitor-teardown-swe-agent-2026-12-05.md). OpenCode remains a separate pinned-source review. Source presence does not establish implementation quality, runtime outcomes, or product ranking.
