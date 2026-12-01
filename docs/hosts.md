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
- A named native conversation with no initialized session receives a Stop
  continuation instructing it to initialize a contract; legacy payloads
  without a conversation ID retain their existing no-session behavior.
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
  profiles + the `tool.execute.before` plugin shim (`gravitas guard`).
- Install: `gravitas init --host opencode --profile fast|balanced|strict`.
- Compatibility (verified 2026-10-15): OpenCode v2.0.28 installed; shim
  hook signature `(input, output)` with args in `output.args` matches the
  official plugin docs verbatim (incl. the `tool.execute.before` arg-mutation
  example); project `.opencode/plugins/` auto-load confirmed in docs, so
  `gravitas init` output lands on the documented load path. No live
  model-backed tool run performed (would spend paid quota); V1
  `permission`-schema profiles ship in `adapters/opencode/permissions/`
  (V1 runtime not installed here -- unvalidated). v2 uses a
  `permissions`-array schema (see `adapters/opencode/README.md`).
- Failure policy is fail-closed: unreachable/slow/broken guard denies
  mutating calls; see shim header.

## Capability differences (honest)

### Lifecycle events and failure behavior

| Host event | Failure behavior | Boundary |
|---|---|---|
| Antigravity `PreToolUse` | Invalid tool payloads are denied. Mutations and shell commands from a named session without a Gravitas contract are denied. | Antigravity ignores nonzero hook exits; startup failure, host timeout, or process termination can prevent the hook from returning its denial. |
| Antigravity `PostToolUse` | Records reads, mutations, and validator ordering. A malformed event yields no usable evidence; it cannot grant permission or create a validator PASS. | Runs after the tool, so it cannot undo or block the completed action. |
| Antigravity `PostInvocation` | Refreshes durable state from the evidence ledger. Missing or invalid session state is not completion evidence. | Recovery metadata only; it does not authorize writes or complete criteria. |
| Antigravity `Stop` | Continues the conversation when the payload/workspace is malformed, a named session is uninitialized, or required evidence is missing or stale. | Legacy events without a conversation ID retain the pre-existing no-session allow behavior. |
| OpenCode `tool.execute.before` | The shim denies when `gravitas guard` is unreachable, times out, returns malformed output, or returns an unknown verdict. Missing session identity denies mutations; missing or degraded contracts deny mutations. | The guard subprocess has a 10-second timeout. If the host itself terminates the plugin before that handler returns, the result depends on host behavior and is not verified as fail-closed. |
| OpenCode `tool.execute.after` | Ambiguous mutations are recorded as unknown and dirty evidence; reads receive credit only with explicit success. | Telemetry runs after the action and cannot block it. OpenCode has no automatic Stop completion gate. |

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

## Generic Agent Skills

Without native enforcement, the skill still works: invariants,
policy records, verification hierarchy, and output format are
host-independent. Enforcement degrades to instruction-following;
say so in the project docs.
