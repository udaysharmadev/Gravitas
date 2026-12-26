<!-- GRAVITAS-CLAUDE-START -->
## GRAVITAS Reliability Protocol

- Inspect files before editing (`read-before-write`).
- Set the task mode and allowed write scope in `.gravitas/claude-code-contract.json` before mutating code.
- The hooks record successful reads and check file edits against the current session and file content. Re-read a file after changing it.
- Shell commands use the runtime's command classifier. Review commands with effects the classifier cannot enumerate.
- Run contract-declared validators via `gravitas validator --session-dir <dir> --validator-id <id> --criterion-id <ac> -- <cmd>` after the final edit.
- Inspect remaining gaps with `gravitas explain --session-dir <dir> [--markdown]` before claiming completion.
<!-- GRAVITAS-CLAUDE-END -->
