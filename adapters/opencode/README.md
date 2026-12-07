# Gravitas OpenCode Adapter

OpenCode support uses AGENTS.md invariants, Agent Skills, custom agents, and
a plugin shim backed by the same Python policy engine as Antigravity. The
shim has separate V1 and V2 entrypoints over one shared guard implementation.
`gravitas init` probes `opencode --version` in a temporary home and selects
V1 or V2.2.5+; if OpenCode is absent it keeps the V1 default. An installed
version outside those pinned contracts is reported instead of guessed.

## What `gravitas init --host opencode` installs

- `.agents/skills/gravitas/` + `gravitas-highstakes/` (shared with Antigravity discovery)
- `.opencode/agents/{investigator,reviewer,impact-auditor,test-adversary}.md`
- `.opencode/plugins/gravitas.js` (one version-selected enforcement shim)
- `.opencode/plugins/gravitas-core.mjs` (shared policy/evidence implementation;
  OpenCode loads `.js` and `.ts` plugin entrypoints, not this helper)
- `opencode.json` permission profile (merged, never clobbered; unparseable
  configs and `opencode.jsonc`-only projects are left untouched with a
  `warnings` entry for manual merge)
- `AGENTS.md` invariant block (idempotent markers)
- `.gravitas/opencode-contract.json` (workspace contract for the shim)

`gravitas doctor --root <project>` checks the selected entrypoint and shared
core against the current adapter source and reports `opencode_plugin_stale`
when they differ. The installer preserves existing project files, so review
local edits before refreshing either installed file.

## Capability differences (honest)

- V1 uses the legacy hook-map API, pinned to `@opencode-ai/plugin` 1.18.23;
  V2.2.5+ uses the `id`/`setup(ctx)` plugin API and `ctx.tool.hook`. Both can
  deny in `execute.before` by throwing. Neither exposes a Stop-gate equivalent,
  so completion remains manual through Gravitas proof/validator evidence.
- The shim's V1 payload contract has an executable fixture for 1.18.23 and a
  source-derived signature fixture at
  `tests/fixtures/opencode/v1.18.29.json`. The latter links the upstream V1
  hook type; it is not a live host observation. Before-hook args are in `output.args`;
  after-hook args are in `input.args`, and its output contains `title`,
  `output`, and `metadata`. The V2 fixture at
  `tests/fixtures/opencode/v2.2.5.json` is derived from the pinned upstream
  Promise API types, not a live payload capture: events carry `tool`,
  `sessionID`, `id`, and `input`, with `status` plus `result` or `error` after
  execution. The adapter only records read evidence for a matching completed
  event with textual result content. V1 accepts the `sessionID`, `sessionId`,
  and `session_id` spellings, rejects conflicting values, and reports missing
  or malformed payload fields.
- `force_ask` resolves to hard deny in the shim (no ask channel).
- The supported tool subset is `read`, `edit`, `write`, `apply_patch`, `bash`,
  `shell`, `patch`, `grep`, `glob`, and `list`; V2 `shell` and `patch` map to
  the same normalized Gravitas actions as V1 `bash` and `apply_patch`.
  Unsupported tools, including `task`, `skill`, and MCP tools, are denied.
- Each allowed `edit`, `write`, `apply_patch`, or `bash` call first writes and
  fsyncs a session/call keyed intent entry. A ledger error denies the call;
  the intent dirties validator freshness even when the host later fails or
  stops. After hooks do not create mutation or validator-success evidence.
  Patch add, update, delete, and move paths are each checked by the guard;
  malformed file headers and unsupported patch forms are denied.
- Validator evidence remains manual (`gravitas validator`, `gravitas repro`).
  A read is credited only when its before/after hooks match on session ID,
  call ID, tool, and args. V1 uses its pinned result shape; V2 requires
  `status: "completed"` and text output/content. The shim then records the
  file digest; the guard accepts it only while the file still matches. The
  digest is captured after the host call and does not prove which bytes the
  host returned.
- To include those mutations in freshness checks, bind validator evidence to
  `.gravitas/sessions/opencode-<sha256(session-id)>/` using the exact session
  ID from OpenCode. The guard reports stale criterion IDs; completion events
  never repair or satisfy evidence. Validator runs bind the append-only
  mutation log's byte-offset generation and prefix digest; rows written after
  that boundary stale the pass regardless of their timestamp. Legacy evidence
  without a cursor is stale whenever session write rows exist.
- The shim shells to `gravitas guard` (python3 required). If unreachable,
  guarded calls are denied; run `gravitas doctor`.
- The workspace contract is shared, while read and mutation evidence is
  filtered by the exact OpenCode session ID. Mutations without a nonempty
  session ID and all tracked calls without a call ID are denied before
  execution. A read without a session ID can run but cannot create
  read-before-write evidence.
