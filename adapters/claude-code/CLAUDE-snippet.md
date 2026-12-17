<!-- GRAVITAS-CLAUDE-START -->
## GRAVITAS Reliability Protocol

- Inspect files before editing (`read-before-write`).
- Declare an explicit task contract and allowed write scope before mutating code.
- Run contract-declared validators via `gravitas validator --session-dir <dir> --validator-id <id> --criterion-id <ac> -- <cmd>` after the final edit.
- Inspect remaining gaps with `gravitas explain --session-dir <dir> [--markdown]` before claiming completion.
<!-- GRAVITAS-CLAUDE-END -->
