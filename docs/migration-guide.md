# Migrating to GRAVITAS

Start with **Core**. It is project-local, portable, and reversible:

```bash
npx skills add udaysharmadev/Gravitas --skill gravitas --agent antigravity --yes
```

Then use it on one bounded task and inspect the result. Keep project-specific rules that do not conflict with its read-before-write and evidence policies.

Choose **Native** only when you want Antigravity hook-based workflow checks. It is a separate plugin rather than a replacement for Core. Follow [install.md](install.md) and use `agy plugin uninstall gravitas-native` to remove it.

GRAVITAS does not replace Antigravity permissions, sandboxing, review, or CI.

## Python distribution name

The next GRAVITAS package uses `gravitas-agent-runtime`; the CLI command stays `gravitas`.
This distribution is not published yet. Until then, install from the source
checkout as described in [install.md](install.md#python-cli-for-opencode).

The existing [PyPI distribution named `gravitas`](https://pypi.org/project/gravitas/)
is another project, linked to [a different source repository](https://github.com/liamrobinson1/gravitas).
Do not uninstall it by name unless you confirm its metadata identifies an older
source install of GRAVITAS. A separate virtual environment avoids conflicts.

## Compatibility review: `v4.0.0-rc.1` to the 5.0 candidate

- The portable Core installation command and Antigravity-first workflow remain
  available. The Native plugin is still optional; OpenCode support adds a
  project-local adapter and does not add an automatic completion gate. Host
  lifecycle behavior is limited to the versions and evidence on the
  [host capability page](hosts.md).
- The existing `doctor`, `status`, `verify`, `gc`, and `validator` CLI
  commands remain. The CLI adds new commands, and `doctor` returns additional
  JSON fields; consumers should tolerate unknown fields.
- Python support remains `>=3.9`. `tomli` is now installed on Python 3.9 and
  3.10 for TOML parsing; Python 3.11 and newer use the standard library.
- Task contracts now require validator commands as argv arrays. Session
  migration details follow.
- Validator evidence carries current command, contract, and source-snapshot
  bindings. Older PASS records remain in their ledgers but must be rerun to
  satisfy the current completion gate.
- New Claude Code installations and detected Go/Rust skills record ownership
  for project upgrade and uninstall. Existing untracked files are preserved.
  Review `gravitas upgrade --root <project>` or
  `gravitas uninstall --root <project>` before adding `--apply`. Shared
  settings, instructions and task contracts remain project-owned.

## Updating existing session data

Back up `.gravitas` before migrating. Run `gravitas migrate --root <project>`
to normalize legacy mode aliases and convert shell-free string-form
`validators[].command` values in `.gravitas/sessions/*/contract.json` into
argv arrays. The new validator runner executes argv directly and does not
interpret a shell command string.

The migration leaves commands that use shell operators, redirection,
expansion, globbing, escaping, platform-specific paths, or multiline syntax
unchanged and lists them under `issues`. Replace those with an explicit argv
array or a checked-in script, then review the contract before running its
validators. The command edits only session contracts and writes converted
contracts in place.

Keep existing evidence ledgers when upgrading. Older validator PASS records
that lack current command, contract, and source-snapshot bindings do not count
as fresh completion evidence; rerun the required validators after upgrading.
`gravitas verify --session-dir <session-dir> --backfill-anchors` can repair a
missing ledger anchor, but does not upgrade old validator evidence or create
a new PASS.
