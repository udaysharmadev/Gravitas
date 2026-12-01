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
- The shim's payload contract is pinned by
  `tests/fixtures/opencode/v1.18.23.json`: before-hook args are in
  `output.args`; after-hook args are in `input.args`, and its output contains
  `title`, `output`, and `metadata`. It accepts the `sessionID`, `sessionId`,
  and `session_id` field spellings, rejects conflicting values, and reports
  missing or malformed payload fields. V2's `setup()`/`ctx.tool.hook` event
  API is unsupported by this V1 shim.
- `force_ask` resolves to hard deny in the shim (no ask channel).
- Unknown tools are passed to policy as visible-only actions and emit a
  warning; they are not treated as known reads or writes.
- Validator evidence remains manual (`gravitas validator`, `gravitas repro`);
  completion events only dirty freshness and never count as PASS evidence.
  `edit`, `write`, `patch`, and mutating `bash` attempts are recorded with
  their OpenCode session ID and conservatively dirty evidence even if they
  fail or their result is ambiguous. Read credit requires an explicit success
  signal. The pinned 1.18.23 SDK's after-hook output type does not declare
  one, so its ordinary payload cannot establish read-before-write credit;
  live host behavior needs further verification.
- When an explicit success is available, the shim records a file digest after
  the read and the guard accepts it only while the file still matches. Older
  entries without a digest require a new read. The digest is captured after
  the host call, so it does not prove which bytes the host returned.
- To include those mutations in freshness checks, bind validator evidence to
  `.gravitas/sessions/opencode-<sha256(session-id)>/` using the exact session
  ID from OpenCode. The guard reports stale criterion IDs; completion events
  never repair or satisfy evidence.
- The shim shells to `gravitas guard` (python3 required). If unreachable,
  guarded calls are denied; run `gravitas doctor`.
- The workspace contract is shared, while completion evidence is filtered by
  the exact OpenCode conversation/session ID. Mutating calls without a
  nonempty session ID are denied before execution. A read with a missing
  session ID emits a diagnostic and cannot create read-before-write evidence.
