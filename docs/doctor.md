# `gravitas doctor`

Run `gravitas doctor` from a project to inspect the runtime and the host setup
for that project. Use `gravitas doctor --root /path/to/project` to inspect an
external working directory.

The JSON output keeps the original runtime component checks at the top level
and groups the expanded report under `runtime`, `hosts`, `components`,
`enabled_capabilities`, `limitations`, and `actions`. Host version probes run
with temporary home and config directories; the Antigravity plugin inventory
uses the read-only `agy plugin list --json` command and omits installation
paths.

`ready` means the required Gravitas runtime assets are present. If optional
host setup is missing or disabled, the command reports `ready_with_limitations`
and gives an action. It exits nonzero only when required runtime assets are
missing. A missing host CLI does not prevent portable skills from working.

The report distinguishes available source files from enabled host features.
For example, an Antigravity bundle can be ready while its installed plugin is
disabled. OpenCode's guard is active only when the project plugin and contract
are installed and the `gravitas` command is on PATH in OpenCode's environment.
OpenCode has no automatic Stop completion hook, so completion remains manual.

When `.opencode/plugins/gravitas.js` is present, doctor selects the V1 or V2
entrypoint from the isolated OpenCode version probe and compares both that file
and `gravitas-core.mjs` with the selected Gravitas runtime. It reports
`project_opencode_plugin_matches_source` and the selected `plugin_api`. A stale
copy adds the `opencode_plugin_stale` action. Doctor does not overwrite project
files, and `gravitas init` preserves existing copies; review local edits before
refreshing the shim or core from the current adapter source.

Host inventory is not a live runtime attestation. An enabled plugin does not
prove that a running host loaded its hooks or that a model followed the skill.
`gravitas doctor` reports an unavailable or failed version probe without
turning an optional host limitation into a core runtime failure.
