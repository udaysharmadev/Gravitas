# Hosts

## Antigravity (first-class)

- **Core**: portable skill at `.agents/skills/gravitas/` (progressive procedures).
- **Native**: `gravitas-native` plugin — `rules/` invariants (always-on),
  hook enforcement (`PreToolUse/PostToolUse/PostInvocation/Stop`),
  specialists in `agents/`. Install: `agy plugin install dist/gravitas-antigravity`.
- Full lifecycle: action lock, scope guard, read-before-write, duplicate
  prevention, evidence ledger, completion gate.
- Hook payload versions are fixture-pinned (`tests/fixtures/antigravity/`).
- Plugin hooks select the first `workspacePaths` entry for session state;
  the list must contain existing absolute directories. Multi-root sessions
  therefore depend on a stable root order. Missing workspace metadata at
  plugin-root launch fails closed for the pre-tool and stop hooks. These
  paths are covered by local subprocess fixtures, not a live host trajectory.
- At `SessionStart`, a native root conversation receives a provisional task
  contract from `lastUserInput`, scoped to the first `workspacePaths` entry.
  This enables ordinary work without manual session initialization. It has no
  inferred acceptance criteria, so Stop reports `UNVERIFIED`; delegation stays
  disabled until a formal task contract is supplied. A session that cannot be
  initialized still denies mutations while allowing read-only inspection.
- For an enclosing validator run in a native conversation, use the explicit
  hook-intercepted form:

  ```bash
  gravitas validator --native --session-dir <current-session> \
    --validator-id unit --criterion-id AC1 -- pytest -q
  ```

  PreToolUse checks that the session and exact argv match the contract, then
  replaces the shell command with the owned runner and a single-use call
  token. The runner requires a captured Git snapshot; the host call is kept
  in the foreground so PostToolUse can be ordered after the owned result.
  This form requires the Antigravity hook and is rejected by direct CLI use.
- Local tests cover the validator intent → owned run → matching PostToolUse
  order and reject a post event that arrives before the validator result. No
  live host trajectory has verified whether all supported Antigravity
  versions preserve overwritten arguments in PostToolUse.
- Pre-tool and stop hooks convert unexpected Python exceptions into a deny or
  continue response. Antigravity documents that nonzero hook exits are
  ignored, so interpreter startup failures, termination, timeouts, or hooks
  that never run cannot be made fail-closed by this handler.

## OpenCode (first-class)

- Invariants via project `AGENTS.md`, procedures via shared skills,
  specialists via `.opencode/agents/`, enforcement via `permission`
  profiles + the version-selected plugin shim (`gravitas guard`).
- Install: `gravitas init --host opencode --profile fast|balanced|strict`.
- The OpenCode V1 payload contract has an executable 1.18.23 fixture and a
  source-derived hook-signature fixture at
  `tests/fixtures/opencode/v1.18.29.json`. The latter links upstream type
  declarations and is not a live observation. OpenCode 2.2.5 selects the V2
  `setup()`/`ctx.tool.hook` entrypoint, with a source-derived event fixture at
  `tests/fixtures/opencode/v2.2.5.json`; that fixture is not a live payload
  capture. `gravitas init` selects the entrypoint from the detected host
  version and rejects versions outside the pinned contracts. In an isolated
  OpenCode 2.2.5 CLI session using a loopback mock provider, the V2 shim recorded
  a successful read and an edit intent, rejected an outside-scope write, and
  recorded no read evidence for a missing file. This is one mocked trajectory;
  real providers and broader V2 behavior remain unverified. Separate
  loopback-provider runs on OpenCode 1.18.23 and 1.18.29 each recorded a
  successful read and edit intent, denied an outside-scope write, and left
  a missing-file read uncredited. Shipped permission profiles use the V1 schema;
  the V2 schema differs (see `adapters/opencode/README.md` and the
  [readiness board](production-readiness.md)).
- Failure policy is fail-closed: unreachable/slow/broken guard denies
  mutating calls; see shim header.

## Capability differences (honest)

### Lifecycle events and failure behavior

| Host event | Failure behavior | Boundary |
|---|---|---|
| Antigravity `PreToolUse` | Invalid tool payloads are denied. Provisional root sessions allow writes only within the active workspace; native child authority still requires a registered contract. A session that failed initialization allows read-only inspection but denies mutations, network actions, and delegation. | Antigravity ignores nonzero hook exits; startup failure, host timeout, or process termination can prevent the hook from returning its denial. |
| Antigravity `PostToolUse` | Records reads, mutations, and validator ordering. A malformed event yields no usable evidence; it cannot grant permission or create a validator PASS. | Runs after the tool, so it cannot undo or block the completed action. |
| Antigravity `PostInvocation` | Refreshes durable state from the evidence ledger. Missing or invalid session state is not completion evidence. | Recovery metadata only; it does not authorize writes or complete criteria. |
| Antigravity `Stop` | Provisional root sessions stop as explicitly `UNVERIFIED`; formal sessions continue when required evidence is missing or stale. An uninitialized native session stops only as `UNVERIFIED`. | Legacy events without a conversation ID retain the pre-existing no-session allow behavior. |
| OpenCode before (`tool.execute.before` V1; `execute.before` V2) | Unknown tools are denied. The guard denies when unreachable, timed out, malformed, or undecidable. Mutations require session/call IDs and a persisted, fsynced intent before the host tool runs; every patch file target is checked. | The guard subprocess has a 10-second timeout. Host termination before the handler returns is not verified as fail-closed. |
| OpenCode after (`tool.execute.after` V1; `execute.after` V2) | A read is credited only for matching before/after session, call, tool, and args; V1 requires its pinned result shape, while V2 requires completed status and text output. Mutation after events do not create evidence. | The pinned V1 wrapper calls after following a returned tool result; failed reads do not reach it. A V2 read and missing-file error were observed through a mock provider; broader live behavior and an automatic Stop completion gate remain unverified. |

These behaviors are local fixture/subprocess coverage. They do not attest to
how every installed host version handles a hook that fails to start or is
terminated at its own deadline.

| Capability | Antigravity Native | OpenCode |
|---|---|---|
| Write/scope gating | hook deny | shim deny + permissions |
| Destructive confirm | `force_ask` | hard deny (no ask channel) |
| Completion gate | automatic Stop hook | manual (`summarize` + evidence) |
| Evidence ledger | automatic | manual via CLI |
| Session isolation | per-conversation | per-workspace contract |
| Guard dependency | none (in-process) | python3 + `gravitas` on PATH |

## Claude Code (hook adapter)

Run `gravitas init --host claude-code --root <project>` with `gravitas` on
`PATH`. The initializer preserves existing settings and adds PreToolUse and
PostToolUse hooks in `.claude/settings.json`. It creates
`.gravitas/claude-code-contract.json` with an initial workspace-wide write
scope. Narrow that scope and select the appropriate mode for each task.
Go and Rust skills are installed when the corresponding project markers exist.

The adapter checks Read, Edit, Write, MultiEdit and Bash requests. Successful
reads are bound to the session and file hash, so a changed file must be read
again before another edit. Bash uses the shared command classifier, whose
ability to enumerate side effects is limited. Other Claude tools are outside
this adapter's matcher. The adapter does not provide an automatic completion
gate. Local CLI fixtures and the loopback probe below cover hook payloads.

## Host capability matrix

The following is a source review dated 2026-12-21. Host features describe
documented integration surfaces. Gravitas capabilities describe what this
repository actually ships. A documented hook does not establish live behavior.

| Capability | Antigravity | OpenCode | Claude Code | Gemini CLI | Codex |
|---|---|---|---|---|---|
| Portable skills | `.agents/skills/` | `.agents/skills/` | `.claude/skills/` | `.gemini/skills/` or `.agents/skills/` | `.agents/skills/` |
| Gravitas integration | Native plugin | Plugin shim | Project initializer and hooks | Portable skills only | Portable skills only |
| Before / after tools | Native hooks | Shim hooks | `PreToolUse` / `PostToolUse` | `BeforeTool` / `AfterTool` | `PreToolUse` / `PostToolUse` |
| Session identity | Conversation ID | Session and call IDs | Adapter uses session ID | Session hooks and payload | Session hooks and payload |
| Context injection | Native session hooks | Manual | Host supports it, adapter unwired | `SessionStart` additional context | `SessionStart` additional context |
| Compaction recovery | Session state and resume | Manual | Host hooks, adapter unwired | `PreCompress` advisory | `PreCompact` / `PostCompact`, unwired |
| Permission decisions | Native allow / deny / ask | Shim allow / deny | Adapter deny or ask; host rules apply | BeforeTool can deny | PreToolUse can block; non-managed hooks require trust |
| Automatic completion gate | Native Stop hook | Manual verification | Manual verification; host has Stop | Manual verification; host has AfterAgent | Manual verification; host has Stop |

On 2026-12-21, Claude Code 2.1.316 ran in a disposable project against a
loopback mock API. The host denied an edit before a read, recorded the read,
then allowed and recorded the edit in the same session. Reproduce on POSIX
with the checkout's Python dependencies and Claude Code installed.

```bash
python scripts/probe_claude_hooks.py
```

The probe uses a dummy key and an isolated home. It exercises one scripted
trajectory without a model provider. Real model behavior and other host
versions remain unverified. Gemini CLI and Codex have no Gravitas native
adapter in this checkout. Host permissions, unsupported tools, hook startup
failures and user interrupts can limit enforcement. Verify the installed host
version and trust settings before relying on hooks.

Sources for the host surfaces are the [Claude skills](https://code.claude.com/docs/en/skills)
and [hooks guide](https://code.claude.com/docs/en/hooks-guide),
[Gemini skills](https://geminicli.com/docs/cli/skills/) and
[hooks reference](https://geminicli.com/docs/hooks/reference/), and
[Codex skills](https://learn.chatgpt.com/docs/build-skills) and
[hooks reference](https://learn.chatgpt.com/docs/hooks).

## Generic Agent Skills

Without native enforcement, the skill still works: invariants,
policy records, verification hierarchy, and output format are
host-independent. Enforcement degrades to instruction-following;
say so in the project docs.
