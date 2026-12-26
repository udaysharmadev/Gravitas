# Install GRAVITAS

GRAVITAS has two modes. **Core** is the portable Agent Skill. **Native** is a
separate Antigravity plugin that packages Core with hook-based workflow checks.

## Core (recommended)

From the project where you use Antigravity IDE:

```bash
npx skills add udaysharmadev/Gravitas --skill gravitas --agent antigravity --yes
```

For Antigravity CLI (`agy`), replace `antigravity` with `antigravity-cli`.
The command creates `.agents/skills/gravitas/` in the current project. This is
project-scoped on purpose: current IDE and CLI global paths differ across
Antigravity releases.

Verify the installed files and canonical hash:

```bash
python3 .agents/skills/gravitas/scripts/doctor.py
```

Update Core with:

```bash
npx skills update gravitas --project --yes
```

Remove it with:

```bash
npx skills remove gravitas --project --agent antigravity --yes
```

## Native (Antigravity hooks)

Native uses the local-plugin install workflow documented by Google. Clone the
repository, build the checked-in distributable bundle, then install that exact
directory:

```bash
git clone --depth 1 https://github.com/udaysharmadev/Gravitas.git
cd Gravitas
python3 -m pip install --user 'jsonschema>=4.0.0'
bash scripts/build-native-bundle.sh
agy plugin install "$PWD/dist/gravitas-antigravity"
```

Native hooks need Python and `jsonschema`. At startup they check the active
interpreter and re-exec with another available Python (`python` or `py -3`)
when that interpreter has `jsonschema` installed. The bundle carries Gravitas'
evidence schema alongside the hook scripts. Keep at least one Python with the
declared JSON Schema dependency available on `PATH`.

Validate the local bundle before installing, then confirm it is staged:

```bash
agy plugin validate "$PWD/dist/gravitas-antigravity"
agy plugin list
```

Validation reports the processed skills, agents, and hooks. The list should
include `gravitas-native`; in the Antigravity CLI TUI, `/hooks` shows loaded hooks.

To refresh Native, pull the repository, rebuild, and run the same local
`agy plugin install` command again. The Antigravity CLI v1.2.1 behavior used in
our verification restaged the existing bundle. To uninstall:

```bash
agy plugin uninstall gravitas-native
```

## Python CLI for OpenCode

The Python distribution is named `gravitas-agent-runtime`; its console command remains
`gravitas`. The distribution has not been published yet, so install the current
source checkout in a virtual environment:

```bash
git clone --depth 1 https://github.com/udaysharmadev/Gravitas.git
cd Gravitas
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
```

On Windows PowerShell, create and activate the environment with
`py -3 -m venv .venv` and `.venv\Scripts\Activate.ps1`, then run
`python -m pip install .`. Start OpenCode from the activated environment so
`gravitas` is on `PATH`.

After the distribution is published, install or upgrade it with:

```bash
python -m pip install --upgrade gravitas-agent-runtime
```

The existing [PyPI project named `gravitas`](https://pypi.org/project/gravitas/)
belongs to another project ([source repository](https://github.com/liamrobinson1/gravitas)).
Do not uninstall it by name unless you confirm it is an older source install of
GRAVITAS. Use an isolated environment when unsure.

For an existing source installation named `gravitas`, create a new virtual
environment and install the current checkout there. Both distributions write
the same CLI and asset paths, so avoid installing them together. Keep the old
environment until `gravitas doctor` and your project checks pass in the new
one. To roll back, reactivate the old environment and restore its matching
Native bundle if you use Native. See [the migration guide](migration-guide.md)
for session data changes.

For projects initialized with the current CLI, preview and apply managed file
updates or removal after installing the desired CLI version:

```bash
gravitas upgrade --root /path/to/project
gravitas upgrade --root /path/to/project --apply
gravitas uninstall --root /path/to/project
gravitas uninstall --root /path/to/project --apply
```

These commands manage only files created and recorded by `gravitas init`.
Modified files, existing files, project configuration and session contracts
are preserved. Newly installed Claude Code and Antigravity skills, including
detected Go and Rust skills, are tracked alongside OpenCode components.
Claude settings, task contracts and shared instruction files are preserved.
Previously installed skills absent from the manifest remain untracked.
Older projects without a manifest require manual review; the
commands do not adopt existing files. Upgrade uses the installed templates and
does not download a package. Review the plan before applying it.

## Troubleshooting

- `npx` unavailable: install a current Node.js/npm release, then rerun Core.
- `agy` unavailable: install Antigravity CLI using [Google’s instructions](https://antigravity.google/docs/cli/install/), and make sure its binary directory is on `PATH`.
- Core not visible: start a new Antigravity conversation and ask which skills are available. Antigravity discovers workspace skills from `.agents/skills/`.
- Native absent from `agy plugin list`: rerun the build command, then pass the absolute `dist/gravitas-antigravity` path to `agy plugin install`.
- Hooks not visible: use `/hooks` in the CLI TUI; plugin staging alone is not a substitute for a new CLI session.

Native hooks are workflow enforcement, not an OS sandbox. Keep Antigravity’s
own permissions and sandboxing enabled for untrusted code. See [SECURITY.md](../SECURITY.md).
