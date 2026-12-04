# Gravitas Proof

`gravitas proof` exports a redacted receipt for the latest session in the
current project. Select a session explicitly with `--session-dir` when needed.

```bash
gravitas proof
gravitas proof --json
gravitas proof --json --output .gravitas/proof.json
gravitas proof --verify                 # verifies .gravitas/proof.json
gravitas proof --verify .gravitas/proof.json
```

The receipt records task and session IDs, runtime and host observations,
contract and repository identities, criteria, required validator results,
freshness, unresolved failures, observed policy denials, and its limitations.
It contains hashes instead of source content, commands, and private checkout
paths. `diff_identity.working_tree_sha256` identifies the Git index and
unignored worktree snapshot; it is not a patch file.

Exports and verification inputs are validated against the published
[completion receipt schema](../schemas/completion-receipt.schema.json). The
runtime loads this schema from the checkout or installed data files; native
bundles carry an adjacent copy for standalone use.

Statuses are `VERIFIED` when the evidence chain is intact, the Git snapshot is
available, all criteria and required validators have fresh bound PASS evidence,
and no unresolved failures remain. `INCOMPLETE` means required evidence is
missing or stale. `BLOCKED` reports a current failure, explicit block, or
unresolved failure. `UNVERIFIED` means the contract, evidence trust, or current
repository snapshot cannot be established.

`--verify` checks the receipt digest and recomputes all claims against the
session's current trusted evidence and repository snapshot. A once-valid
receipt becomes invalid when the underlying state changes. The evidence anchor
is tamper-evident only while its user-local anchor store remains outside the
attacker-controlled write scope. Policy denial coverage includes only events
recorded in the session ledger; host-level denials may not be visible.

The reproducible stale-to-fresh demonstration is `python -m unittest
tests.test_proof`: it mutates the repository after a PASS, checks the receipt
reports `INCOMPLETE`, reruns the declared validator, then checks that the new
receipt reports `VERIFIED` and verifies against current evidence.
