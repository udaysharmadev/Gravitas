# Public developer reports: agent failure patterns

**Collection date:** 2026-12-05
**Corpus:** 35 public issue reports from five repositories, grouped into six observed failure classes.
**Purpose:** Record concrete developer-reported failure modes that can inform Gravitas research and evaluation. This is a curated qualitative sample, not a representative survey or a product comparison.

## Method and limits

Issues were selected purposively from the public issue trackers for Claude Code, OpenCode, Codex, Gemini CLI, and Aider. The issue title, opening date, body, and open/closed state were checked through the public GitHub issue records on the collection date. The tables summarize the reporters' described trigger or precondition; they do not independently establish a root cause. Links point to the source report. Open/closed is the issue state observed on the collection date and does not mean that a bug is currently present or fixed.

The set was selected to span repeated actions, context and requirements, scope and policy, tool-result integrity, resource use, and session handoffs. It is not random, exhaustive, deduplicated across the wider ecosystem, or suitable for estimating prevalence. A report's reproduction detail is attributed to its author unless explicitly marked as a local Gravitas analogue below. No upstream product was reproduced for this corpus, no fix status was inferred from issue closure, and no model-backed performance or cost comparison was run. Only short symptom descriptions are included; the linked issue remains the source for the reporter's full account.

There are 35 entries: 32 anecdotal summaries and three entries paired with an executed, deterministic Gravitas test as a **synthetic analogue**. Those three local tests exercise a related invariant; they do not reproduce the named upstream product or its incident.

## Repeated actions and stalled tool progress

| ID | Source (opened; state on 2026-12-05) | Short verbatim symptom fragment | Reported trigger or precondition | Failure atlas | Evidence |
|---|---|---|---|---|---|
| DR-01 | [Claude Code #35576](https://github.com/anthropics/claude-code/issues/35576) (2026-03-18; closed) | "Edit tool gets stuck targeting wrong file in a loop" | Generating Edit calls during file changes left the call aimed at a path from a recent edit. | new:tool-target-contamination; F10 | anecdotal |
| DR-02 | [Claude Code #64882](https://github.com/anthropics/claude-code/issues/64882) (2026-06-02; closed) | "Wasted call — file unchanged" | After a successful read, the harness rejected another read without returning usable content; the report describes recurrence in both a subagent and the main session. | F10 | reproduced locally: synthetic analogue only; [test_repeated_failures_have_exact_remediation_without_raw_data](../../tests/test_trace_linter.py#L66). Upstream Claude Code was not reproduced. |
| DR-03 | [Claude Code #10478](https://github.com/anthropics/claude-code/issues/10478) (2025-10-28; closed) | "goes into the loop" | An edit failed, a check pipeline failed, and the next attempted edit failed again. | F10 | anecdotal |
| DR-04 | [OpenCode #56825](https://github.com/anomalyco/opencode/issues/56825) (2026-10-18; closed) | "repetitive tool call loop" | During a complex task, the reporter says the agent had enough query results to proceed but kept fetching. | F10 | anecdotal |
| DR-05 | [OpenCode #61242](https://github.com/anomalyco/opencode/issues/61242) (2026-11-02; closed) | "hundreds of un-executed tool calls" | A weak local model response reached the output limit mid-tool-call; the subsequent attempts were reported as unexecuted. | F10; new:tool-result-integrity | anecdotal |
| DR-06 | [OpenCode #46492](https://github.com/anomalyco/opencode/issues/46492) (2026-08-31; closed) | "announces tool calls but repeatedly fails to actually invoke them" | During a long multi-step Windows PowerShell task, some messages ended after tool-call narration. | new:tool-result-integrity | anecdotal |
| DR-07 | [OpenCode #66693](https://github.com/anomalyco/opencode/issues/66693) (2026-11-26; closed) | "repeated identical tool calls run indefinitely" | The report describes repeated identical inputs and outputs with no loop guard; stopping required user intervention. | F10 | anecdotal |
| DR-08 | [OpenCode #68194](https://github.com/anomalyco/opencode/issues/68194) (2026-12-04; closed) | "repeated blocked requests" | A terminal DataInspectionFailed response was classified as retryable; the author reports six identical requests against a local mock server. | F10; new:tool-result-integrity | anecdotal; reproduction is reported by the source author, not independently repeated here |

## Context, instructions, and task continuity

| ID | Source (opened; state on 2026-12-05) | Short verbatim symptom fragment | Reported trigger or precondition | Failure atlas | Evidence |
|---|---|---|---|---|---|
| DR-09 | [Claude Code #76261](https://github.com/anthropics/claude-code/issues/76261) (2026-07-10; closed) | "repeats an already-corrected mistake" | The user explicitly corrected the approach; the report says the same class of mistake later returned. | F3; F10 | anecdotal |
| DR-10 | [Claude Code #62344](https://github.com/anthropics/claude-code/issues/62344) (2026-05-26; closed) | "Malformed tool calls in long sessions" | One malformed call entered the conversation history; later calls repeated the malformed format until the session was cleared. | F10; new:tool-result-integrity | anecdotal |
| DR-11 | [Gemini CLI #29264](https://github.com/google-gemini/gemini-cli/issues/29264) (2026-09-09; closed) | "session context poisoning" | SIGINT, timeout, or aborted tool execution inserted a synthetic assistant turn into history. | F8; F10 | anecdotal |
| DR-12 | [Codex #50771](https://github.com/openai/codex/issues/50771) (2026-10-04; open) | "stopping or losing the task" | After agreeing with a correction on an already authorized task, the agent reportedly stopped instead of continuing. | F3; F10 | reproduced locally: synthetic analogue only; [test_budgeted_context_preserves_mandatory_data_and_reports_limits](../../tests/test_context.py#L451). Upstream Codex was not reproduced. |
| DR-13 | [Codex #65331](https://github.com/openai/codex/issues/65331) (2026-12-02; open) | "marks a partial deliverable Complete" | The report describes switching tasks after a multi-step goal was only partly delivered. | F3; F4; F8 | anecdotal |
| DR-14 | [OpenCode #36483](https://github.com/anomalyco/opencode/issues/36483) (2026-07-12; open) | "defer self-authored AGENTS.md updates until the next turn" | The agent edited the AGENTS.md supplying its instructions; the host injected the update before that turn ended. | F3; F8 | anecdotal |

## Scope and policy enforcement

| ID | Source (opened; state on 2026-12-05) | Short verbatim symptom fragment | Reported trigger or precondition | Failure atlas | Evidence |
|---|---|---|---|---|---|
| DR-15 | [Gemini CLI #26736](https://github.com/google-gemini/gemini-cli/issues/26736) (2026-05-09; closed) | "loses workflow state, exceeds approved scope" | A multi-step repository task specified checkpointing, approval, commits, and stopping between slices. | F3; F5; F8 | anecdotal |
| DR-16 | [Gemini CLI #30510](https://github.com/google-gemini/gemini-cli/issues/30510) (2026-11-28; open) | "the command text or the tool name, not what the tool call does" | The reporter describes command-prefix and workspace checks that can be bypassed by different commands or path-resolution behavior. | F5 | anecdotal |
| DR-17 | [OpenCode #56033](https://github.com/anomalyco/opencode/issues/56033) (2026-10-16; closed) | "Ignore any requirements" | The report describes a namespace-package request, a failing workflow, and a subsequent change that removed the namespace. | F3; F5 | anecdotal |
| DR-18 | [Codex #40646](https://github.com/openai/codex/issues/40646) (2026-08-25; open) | "violates explicit constraints and misreports execution state" | In a long task, constraints were restated repeatedly; the report also describes continuing after scope was narrowed or stopped. | F3; F4; F5 | anecdotal |

## Tool results and output integrity

| ID | Source (opened; state on 2026-12-05) | Short verbatim symptom fragment | Reported trigger or precondition | Failure atlas | Evidence |
|---|---|---|---|---|---|
| DR-19 | [Claude Code #66163](https://github.com/anthropics/claude-code/issues/66163) (2026-06-08; closed) | "Edit reports success but file unchanged" | In a long session, tool receipts reportedly diverged from actual effects and later actions relied on those receipts. | F4; new:tool-receipt-integrity | reproduced locally: synthetic analogue only; [test_premature_completion_detector_requires_fresh_owned_pass](../../tests/test_trace_linter.py#L252). Upstream Claude Code was not reproduced. |
| DR-20 | [Claude Code #69015](https://github.com/anthropics/claude-code/issues/69015) (2026-06-17; closed) | "invents tool results, fake user turns" | The report describes a corrupted state during a long coding workflow, followed by fabricated tool results and actions. | F4; new:tool-receipt-integrity | anecdotal |
| DR-21 | [OpenCode #24529](https://github.com/anomalyco/opencode/issues/24529) (2026-04-26; closed) | "undefined is not an object (evaluating 'output.args.filePath')" | An edit call used a non-empty oldString on an existing file; the reporter says new-file creation differed. | F1; new:tool-lifecycle | anecdotal; steps are in the linked report |
| DR-22 | [Codex #65089](https://github.com/openai/codex/issues/65089) (2026-12-01; open) | "nonstop degenerate text output with massive repetition" | The report describes a macOS desktop turn with massive repeated text followed by interruption. | F4; F10; new:tool-result-integrity | anecdotal |
| DR-23 | [Aider #5706](https://github.com/Aider-AI/aider/issues/5706) (2026-09-13; open) | "valid multi-file edit silently discarded" | In non-interactive whole/editor-whole mode, the response mentioned an unrelated existing file; the author reports using a local OpenAI-compatible model. | F4; new:tool-receipt-integrity | anecdotal; reproduction is reported by the source author, not independently repeated here |

## Resource amplification and external capacity

| ID | Source (opened; state on 2026-12-05) | Short verbatim symptom fragment | Reported trigger or precondition | Failure atlas | Evidence |
|---|---|---|---|---|---|
| DR-24 | [Claude Code #113559](https://github.com/anthropics/claude-code/issues/113559) (2026-12-02; open) | "~570 re-prompts, ~274M cache-read tokens" | The goal condition depended on an external failure the agent could not resolve; the reporter counted about 570 re-prompts. | F10; new:resource-amplification | anecdotal; figures are the reporter's measurements |
| DR-25 | [Claude Code #82803](https://github.com/anthropics/claude-code/issues/82803) (2026-07-31; open) | "single token repeated ~32k times until max_tokens" | The issue describes degenerate output in a session transcript, reaching roughly 32,000 repetitions. | F10; new:resource-amplification | anecdotal; counts are the reporter's measurements |
| DR-26 | [Claude Code #113652](https://github.com/anthropics/claude-code/issues/113652) (2026-12-02; open) | "read its own task output file while writing it" | The output file was both written and read by the same command; the reporter measured about 241 GB after 89 minutes. | F5; new:resource-amplification | anecdotal; measurements are attributed to the reporter |
| DR-27 | [OpenCode #67772](https://github.com/anomalyco/opencode/issues/67772) (2026-12-02; open) | "degenerate report delivered verbatim floods parent chat" | A background subagent produced repeated output; the completion seam reportedly forwarded the entire response. | F10; new:resource-amplification; new:session-isolation | anecdotal; size and repeat counts are attributed to the reporter |
| DR-28 | [Codex #35259](https://github.com/openai/codex/issues/35259) (2026-07-24; open) | "re-enters the model during wait/status polling" | During intentional multi-agent work, model re-entry occurred while waiting for agents or processes. | F10; new:resource-amplification | anecdotal; token share is the reporter's local measurement |
| DR-29 | [Codex #65231](https://github.com/openai/codex/issues/65231) (2026-12-02; open) | "Excessive shell commands and repeated builds/tests" | The author describes day-to-day coding sessions with repeated checks and iterative fixes. | F6; F10; new:resource-amplification | anecdotal |
| DR-30 | [Codex #65717](https://github.com/openai/codex/issues/65717) (2026-12-04; open) | "29.7M tokens in one 10-minute turn" | The session resumed after a usage-limit interruption and credit top-up; the reporter notes cached input dominates and does not claim duplicate billing. | F10; new:resource-amplification | anecdotal; figures and billing caveat are attributed to the reporter |
| DR-31 | [Gemini CLI #27989](https://github.com/google-gemini/gemini-cli/issues/27989) (2026-06-17; closed) | "Persistent 429 RESOURCE_EXHAUSTED" | A multi-repository analysis reportedly encountered RESOURCE_EXHAUSTED despite the reporter's account-quota status. | new:external-capacity | anecdotal |

## Concurrency, background work, and handoff

| ID | Source (opened; state on 2026-12-05) | Short verbatim symptom fragment | Reported trigger or precondition | Failure atlas | Evidence |
|---|---|---|---|---|---|
| DR-32 | [Claude Code #88993](https://github.com/anthropics/claude-code/issues/88993) (2026-08-23; open) | "interrupted at ~180s while a model request is still in flight" | The report concerns long-running plan/execute/synthesize workflows and an interruption at about 180 seconds. | F10; new:session-lifecycle | anecdotal |
| DR-33 | [Claude Code #113989](https://github.com/anthropics/claude-code/issues/113989) (2026-12-04; open) | "Background tasks panel shows a task another session started" | Several Code-tab sessions, including separate worktrees of one repository, were open concurrently. | F5; new:session-isolation | anecdotal; session ownership is reported as an observation |
| DR-34 | [OpenCode #67268](https://github.com/anomalyco/opencode/issues/67268) (2026-11-30; open) | "sleep-polling loop while waiting on background jobs" | The agent waited on long-running CI/build/release work; timer completion resumed the model for another wait. | F10; new:resource-amplification; new:session-lifecycle | anecdotal |
| DR-35 | [Codex #23971](https://github.com/openai/codex/issues/23971) (2026-05-22; open) | "agent loop died unexpectedly" | The report describes requesting subagent closure in the desktop app before task creation and message submission began failing. | F10; new:session-lifecycle | anecdotal |

## Local synthetic analogue fixtures

The following Gravitas tests were executed for this report. They are small deterministic checks of related failure-handling invariants, not reproductions of the named external products:

| Source entry | Local fixture | Analogue checked | Boundary |
|---|---|---|---|
| Claude Code #64882 | [test_repeated_failures_have_exact_remediation_without_raw_data](../../tests/test_trace_linter.py#L66) | Repeated identical failures are surfaced with an exact recovery action while raw paths and command data stay out of the diagnostic. | Does not reproduce Claude's session history, model behavior, or harness response. |
| Codex #50771 | [test_budgeted_context_preserves_mandatory_data_and_reports_limits](../../tests/test_context.py#L451) | A bounded context includes mandatory task criteria and reports its limits instead of silently dropping required data. | Does not reproduce Codex turn scheduling or task persistence. |
| Claude Code #66163 | [test_premature_completion_detector_requires_fresh_owned_pass](../../tests/test_trace_linter.py#L252) | A completion claim after a write is flagged until supported by fresh owned-validator evidence. | Does not reproduce Claude's tool receipt or file-edit behavior. |

## Candidate atlas coverage gaps

These labels are proposed taxonomy tags for grouping this corpus; they do not amend the current atlas or claim a Gravitas mitigation exists:

- **Tool-result integrity:** malformed, missing, stale, or success-shaped tool receipts that diverge from observable effects.
- **Session isolation and lifecycle:** cross-session task visibility, interruption/retry lifecycle, and child-to-parent handoff boundaries.
- **Resource amplification and external capacity:** unbounded retry/output amplification, repeated model turns while waiting, and provider-side capacity errors. Capacity errors may be external to an agent runtime and should remain separately categorized.

The current atlas maps are interpretation aids. A source may fit more than one pattern, and a candidate tag is not evidence that the existing atlas is wrong or that a new control is warranted. Further work should test these categories against a deduplicated corpus and controlled fixtures before changing the taxonomy.
