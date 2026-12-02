# Gravitas OpenCode Adapter

First-class OpenCode support via native surfaces: AGENTS.md invariants,
Agent Skills, custom agents, `permission` configuration, and a JS plugin
shim (`tool.execute.before`) backed by the same Python policy engine as
Antigravity. The shim implements the OpenCode V1 plugin API contract from
`@opencode-ai/plugin` 1.18.23, pinned by a payload fixture and CI tests.
OpenCode V2 has a separate plugin-hook API and permissions schema; this shim
does not claim V2 support or live-host compatibility beyond the fixture.

## What `gravitas init --host opencode` installs

- `.agents/skills/gravitas/` + `gravitas-highstakes/` (shared with Antigravity discovery)
- `.opencode/agents/{investigator,reviewer,impact-auditor,test-adversary}.md`
- `.opencode/plugins/gravitas.js` (enforcement shim)
- `opencode.json` permission profile (merged, never clobbered; unparseable
  configs and `opencode.jsonc`-only projects are left untouched with a
  `warnings` entry for manual merge)
- `AGENTS.md` invariant block (idempotent markers)
- `.gravitas/opencode-contract.json` (workspace contract for the shim)

`gravitas doctor --root <project>` compares an installed shim with the current
adapter source and reports `opencode_plugin_stale` when they differ. The
installer preserves existing project files, so review local edits before
refreshing `.opencode/plugins/gravitas.js` from the adapter.

## Capability differences (honest)

- The supported V1 API has `tool.execute.before` (block by throwing) and
  `tool.execute.after`, but no Stop-gate equivalent. Completion gating runs
  manually via `gravitas summarize` + validator evidence, not automatic denial.
- The shim's V1 payload contract has an executable fixture for 1.18.23 and a
  source-derived signature fixture at
  `tests/fixtures/opencode/v1.18.29.json`. The latter links the upstream V1
  hook type; it is not a live host observation. Before-hook args are in `output.args`;
  after-hook args are in `input.args`, and its output contains `title`,
  `output`, and `metadata`. It accepts the `sessionID`, `sessionId`, and
  `session_id` field spellings, rejects conflicting values, and reports
  missing or malformed payload fields. V2's `setup()`/`ctx.tool.hook` event
  API is unsupported by this V1 shim.
- `force_ask` resolves to hard deny in the shim (no ask channel).
- The supported V1 subset is `read`, `edit`, `write`, `apply_patch`, `bash`,
  `grep`, `glob`, and `list`. Unsupported tools, including `task`, `skill`, and
  MCP tools, are denied before execution.
- Each allowed `edit`, `write`, `apply_patch`, or `bash` call first writes and
  fsyncs a session/call keyed intent entry. A ledger error denies the call;
  the intent dirties validator freshness even when the host later fails or
  stops. After hooks do not create mutation or validator-success evidence.
  `apply_patch` add, update, delete, and move paths are each checked by the
  guard; malformed file headers and unsupported patch forms are denied.
- Validator evidence remains manual (`gravitas validator`, `gravitas repro`).
  A read is credited only when its before/after hooks match on session ID,
  call ID, tool, and args and the after result has the pinned V1 shape. The
  V1.18.23 tool wrapper calls `after` after a built-in tool returns, while a
  failed built-in read exits before that hook; this call-site behavior, not a
  `success` field, establishes a successful read. The shim then records the
  file digest; the guard accepts it only while the file still matches. The
  digest is captured after the host call and does not prove which bytes the
  host returned.
- To include those mutations in freshness checks, bind validator evidence to
  `.gravitas/sessions/opencode-<sha256(session-id)>/` using the exact session
  ID from OpenCode. The guard reports stale criterion IDs; completion events
  never repair or satisfy evidence.
- The shim shells to `gravitas guard` (python3 required). If unreachable,
  guarded calls are denied; run `gravitas doctor`.
- The workspace contract is shared, while read and mutation evidence is
  filtered by the exact OpenCode session ID. Mutations without a nonempty
  session ID and all tracked calls without a call ID are denied before
  execution. A read without a session ID can run but cannot create
  read-before-write evidence.
