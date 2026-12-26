# GRAVITAS production-readiness gates

Last reviewed: **2026-12-21** for merged PRs #243 through #247 and their CI evidence. The PyPI availability check and older evidence remain tied to their recorded dates and commits. This board distinguishes locally verified properties from release readiness. The review base is `main` at
`89596865113641bcbd0f269322adc3e60a6998fd`; the runtime baseline includes
PR #189's changes at `11cf1376ea1e248a2c336be2c1fa2fa4bc6c702d`. This board
records implementation and evidence boundaries, not release approval.
It includes PRs
[#122](https://github.com/udaysharmadev/Gravitas/pull/122),
[#126](https://github.com/udaysharmadev/Gravitas/pull/126),
[#128](https://github.com/udaysharmadev/Gravitas/pull/128),
[#129](https://github.com/udaysharmadev/Gravitas/pull/129),
[#130](https://github.com/udaysharmadev/Gravitas/pull/130),
[#131](https://github.com/udaysharmadev/Gravitas/pull/131),
[#132](https://github.com/udaysharmadev/Gravitas/pull/132), and
[#133](https://github.com/udaysharmadev/Gravitas/pull/133),
[#185](https://github.com/udaysharmadev/Gravitas/pull/185),
[#186](https://github.com/udaysharmadev/Gravitas/pull/186),
[#187](https://github.com/udaysharmadev/Gravitas/pull/187), and
[#188](https://github.com/udaysharmadev/Gravitas/pull/188),
[#189](https://github.com/udaysharmadev/Gravitas/pull/189),
[#192](https://github.com/udaysharmadev/Gravitas/pull/192), and
[#193](https://github.com/udaysharmadev/Gravitas/pull/193), and
[#196](https://github.com/udaysharmadev/Gravitas/pull/196), and
[#197](https://github.com/udaysharmadev/Gravitas/pull/197), [#209](https://github.com/udaysharmadev/Gravitas/pull/209), [#210](https://github.com/udaysharmadev/Gravitas/pull/210), [#211](https://github.com/udaysharmadev/Gravitas/pull/211), [#212](https://github.com/udaysharmadev/Gravitas/pull/212), [#213](https://github.com/udaysharmadev/Gravitas/pull/213), and [#214](https://github.com/udaysharmadev/Gravitas/pull/214), [#216](https://github.com/udaysharmadev/Gravitas/pull/216), [#217](https://github.com/udaysharmadev/Gravitas/pull/217), [#218](https://github.com/udaysharmadev/Gravitas/pull/218), [#219](https://github.com/udaysharmadev/Gravitas/pull/219), [#220](https://github.com/udaysharmadev/Gravitas/pull/220), [#221](https://github.com/udaysharmadev/Gravitas/pull/221), [#222](https://github.com/udaysharmadev/Gravitas/pull/222), and [#223](https://github.com/udaysharmadev/Gravitas/pull/223). The source-linked
research includes [the project review](project-review-2026-11-03.md), the
[5.0 system audit](research/gravitas-next-generation.md), and the
[pre-push validation](prepush-validation-2026-11-03.md).

Recent evidence additions include merged PRs [#243](https://github.com/udaysharmadev/Gravitas/pull/243) through [#247](https://github.com/udaysharmadev/Gravitas/pull/247). They cover managed host skills, the Claude hook probe, benchmark cost reporting, evidence refresh, and the public adoption snapshot.

| Gate | Status | Evidence / remaining boundary |
|---|---|---|
| Agent Skills format | TESTED | Frontmatter and portable skill structure have deterministic validators. Format conformance is not runtime enforcement. |
| Core project scaffolding | TESTED | Non-clobbering/idempotent init paths pass unit tests and clean installed external-workspace checks for both hosts. On 2026-12-21, the source-checkout CLI under Python 3.14.6 initialized an isolated project with OpenCode v2.2.5; init selected plugin API V2 and doctor reported `ready_with_limitations` with project plugin/source parity. No model or tool action was run. |
| Native generated bundle | TESTED | Canonical-source and deterministic SHA-256 manifest parity checks pass. On 2026-12-21, Antigravity CLI 1.4.9 installed the generated bundle into an isolated temporary HOME. `agy plugin validate <installed-path> --strict --json` exited 0 with 3 agents, 1 hook, 1 rule, and 2 skills; its only finding was an informational generic-icon note. `agy plugin list --json` showed the temporary install enabled. This verifies CLI installation and manifest validation, not runtime hook execution or the release installation matrix. |
| Runtime evidence reduction | TESTED | Latest required-validator failures block completion; assigned coverage and saved recovery state share the reducer. |
| Failure-guided recovery | TESTED / PARTIAL | Hypotheses link to hash-chained reproducer outcomes; the CLI caps two diagnosis cycles and three patch samples. Treatment-vs-control convergence and tool-call overhead remain unmeasured. |
| Candidate tournament | TESTED / PARTIAL | The seeded `wrong_patch_corpus.py --tournaments` diagnostic compares synthetic alternatives without model calls. The opt-in `gravitas bench run --tournament-candidates 2..5` path runs isolated model candidates, retains each trajectory, and aggregates token/time costs; it selects by complete validator outcome before patch size. No model win-rate or paired comparative result has been measured; follow-up evidence remains open in #67/#79. |
| Trace diagnostics | PARTIAL | `gravitas trace-lint` detects repeated unresolved failures, unchanged repeated reads, and validator PASSes followed by writes. It is bounded and diagnostic-only; current ledgers do not expose every tool call, plan revision, or completion claim. |
| Full host lifecycle | PARTIAL | Local native validator intent/run/PostToolUse ordering, async-shell reconciliation, and OpenCode mutation-generation freshness are tested. Fixtures pin malformed and aliased payloads, interleaved OpenCode sessions, slow-guard denial, uninitialized sessions, and stale installed-shim detection (`tests/test_adapter.py`, `tests/test_opencode.py`, `tests/test_lifecycle.py`, `tests/test_cli.py`; `gravitas doctor`). A local OpenCode 2.2.5 mock-provider trajectory exercised a read, edit, missing-file error, and scope denial; it was not a real model trajectory. Overwritten-argument behavior and delegated scheduling still need live Antigravity verification. |
| OpenCode adapter | PARTIAL | Fixtures cover call-correlated reads, mutation guards, unknown-tool denial, and session-scoped validator freshness. On 2026-12-09, OpenCode 1.18.23 and 1.18.29 each ran in an isolated project with a loopback mock provider after correcting the V1 entrypoint exports. These runs and an earlier 2.2.5 run recorded a read and its digest, an in-scope edit intent and changed file, a missing-file error with no read evidence, and an outside-scope write denial with no file created. On 2026-12-21, OpenCode v2.2.5 CLI init selected V2 and doctor confirmed plugin/source parity in a disposable workspace. This exercised setup detection only. Real-provider behavior, validator freshness invalidation in a live host, and more complex event sequences remain unverified. |
| Delegated child handoff | TESTED / PARTIAL | Local hook tests cover scope intersection, parent validator inheritance, anchored evidence handoff, sibling conflict downgrade, registration cancellation, deadlines, and active-work stop blocking. Cancellation revokes future hook authority but cannot stop host-owned processes. Live Antigravity scheduling and process behavior remain unverified. |
| PyPI distribution identity | PARTIAL | PR [#220](https://github.com/udaysharmadev/Gravitas/pull/220) selects the candidate `gravitas-agent-runtime` distribution name, while the `gravitas` PyPI project belongs to another spherical-harmonics package ([PyPI listing](https://pypi.org/project/gravitas/), [source repository](https://github.com/liamrobinson1/gravitas)). The CLI command remains `gravitas`; PR [#223](https://github.com/udaysharmadev/Gravitas/pull/223) updates installed-version lookup to `gravitas-agent-runtime`. The new distribution is not published. The [PyPI JSON endpoint](https://pypi.org/pypi/gravitas-agent-runtime/json) returned 404 on 2026-12-13, indicating no registered project at check time; this does not reserve the name, so recheck before the release candidate. The published install/upgrade path remains unverified. |
| Wheel/sdist installation | TESTED / PARTIAL | At main `561525c3`, the `4.0.0` wheel and sdist were built from the same source revision, then installed separately with dependencies in clean Python 3.14.6 macOS arm64 virtual environments. Each installed CLI initialized an external OpenCode project and `doctor` reported `mode: installed`, required runtime assets present, plugin source parity, and `ready_with_limitations`. On 2026-12-12 at source `40e34f6`, rebuilt both artifacts and ran `scripts/check_installed_package.py` against each in a disposable Python 3.14.6 environment; both passed installed-mode detection, `doctor`, policy decision, external OpenCode initialization with existing configuration preserved and repeat-init idempotence, and Antigravity skill initialization. Those local installs used `--no-deps` and shared preinstalled development dependencies; the build used the host's setuptools 83 from Python 3.10, so they do not establish clean dependency resolution. PR #209 added clean dependency-resolving wheel and sdist installs to the Ubuntu Python 3.9/3.12/3.14 matrix; PR #210 extended that helper to Windows Python 3.12. The [PR #210 verification run](https://github.com/udaysharmadev/Gravitas/actions/runs/48965980502) passed all four platform jobs. PR #212 added a repeat install of each same artifact and an uninstall probe for distribution metadata, importable module, console script, and runtime assets; its [verification run](https://github.com/udaysharmadev/Gravitas/actions/runs/49004747234) passed all four matrix jobs. A local Python 3.14.6 macOS run of the helper passed for both artifacts. PR #221's [verification run](https://github.com/udaysharmadev/Gravitas/actions/runs/49106006002) passed the macOS 15 arm64 Python 3.14 package helper: both the wheel and sdist passed clean install, repeat-install, and uninstall checks. The post-merge [main run](https://github.com/udaysharmadev/Gravitas/actions/runs/49106574647) passed the full workflow. An upgrade from an older release and the full release-candidate OS/Python/host matrix remain open. |
| Python/platform support | PARTIAL | Package preserves Python >=3.9; CI covers Ubuntu 3.9/3.12/3.14 and Windows 3.12 with Node 22. PRs #210 and #212 validate clean artifact installation, repeat installation, and uninstall on those combinations. The macOS 15 arm64 Python 3.14 job adds a separate artifact smoke test; PR #221's verification run passed that job and the existing Linux/Windows checks. These checks do not cover every supported host/OS combination. Python 3.9 is upstream end-of-life. |
| Benchmark outcome integrity | TESTED | Failed checkpoints and mandatory validators prevent a solve; contradictory components and duplicate criteria are rejected. PR #126 also makes tier/trigger evaluators require complete, unique, correctly typed inputs and enforces thresholds. PR #128 hardens the legacy trace scorer; it remains outside release scoring. |
| Licensed repository fixture | TESTED / DEVELOPMENT | BF-006 pins an MIT-licensed revision, maps four success criteria to named validators, and keeps its hidden validator outside the solver worktree. The baseline reproduction fails AC-001..003 and passes the regression check; a candidate based on the historical fix changes only the declared target and passes all four validators. Both schema-valid episodes are retained. This is a deterministic development fixture, not a secret holdout or model comparison. See [BF-006 task](../benchmarks/repository_tasks/tier_eval_completeness/README.md), [baseline episode](../benchmarks/repository_tasks/tier_eval_completeness/baseline-episode.json), and [known-valid-fix episode](../benchmarks/repository_tasks/tier_eval_completeness/known-valid-fix-episode.json). |
| Benchmark corpus | PARTIAL | 52 registered specs, 10 lanes, three holdouts; executable factory still rotates five synthetic exercises. HARV specifications are not real-repository runner integration; `BF-006` adds a seeded pinned-archive task under `benchmarks/repository_tasks/tier_eval_completeness/`. |
| Scaffold metric instrumentation | TESTED | Solved-token cost, amortized tokens and duration per successful episode, time to first validator PASS, and episode-level failure fingerprints have seeded fixture coverage and n/a handling. Amortized costs include failed valid attempts and expose measurement coverage. Instrumentation does not establish comparative performance. |
| Publication eligibility | TESTED | Explicit repository provenance, paired revision consistency, uniqueness, and >=30 distinct tasks with >=5 valid paired runs per task are required. The gate checks declarations, not artifact authenticity. |
| Comparative results | BLOCKED | No eligible licensed repository experiment or published paired dataset is established. |
| Measured performance claims | BLOCKED | No model gains, cost reduction, or competitor superiority were measured by this upgrade. |
| Runtime overhead measurements | MEASURED / PARTIAL | PR #188's [GitHub Actions run](https://github.com/udaysharmadev/Gravitas/actions/runs/47679210546) records p50/p95 milliseconds on Ubuntu 24.04 x86_64 / Python 3.12.16 (15 samples; full repository index: 8): CLI startup 47.012/51.429; read-only guard 56.042/56.688; PreToolUse read 85.982/86.675; warm context compilation 10.386/10.665; 1,000-event ledger verification 4.713/4.739; no-op validator runner 120.016/120.700; cold full-repository index 3252.697/3264.135. One context compile peaked at 4,012,497 traced bytes. Validator timing includes a no-op command, process startup, snapshot checks, and evidence append; these are single-run hosted-runner diagnostics, not live-host, real-validator, cross-run, or paired-task overhead results. |
| Community link registry | TESTED / PARTIAL | PR #214 recorded direct requests to all 19 original Instagram URLs on 2026-12-12; the page tool could not access any. All canonical links remain preserved and creator/content/metrics/thumbnail-rights fields remain pending. Its [PR verification run](https://github.com/udaysharmadev/Gravitas/actions/runs/49008900915) and [post-merge main run](https://github.com/udaysharmadev/Gravitas/actions/runs/49009449150) passed. |
| Public README claims | TESTED | PR #132 restores the project explanation, setup paths, policy/evidence details, research and benchmark findings, original community post links, contributor wall, and Star History. PR #216 adds a dated GitHub/Skills.sh adoption snapshot. PR #247 refreshes that snapshot to 2026-12-21 and preserves the Star History chart. The public-claims check passes in CI. |
| Research coverage | SOURCE REVIEW COMPLETE / QUALITATIVE | Issue #64's 8 papers and 3 additional papers named by the 5.0 brief have full-text reviews (11 distinct papers; [research notes](research/gravitas-next-generation.md)); #72 has four pinned source-level teardowns ([Agentless](research/competitor-teardown-2026-12-05.md), [SWE-agent](research/competitor-teardown-swe-agent-2026-12-05.md), [Aider](research/competitor-teardown-aider-2026-12-05.md), [OpenCode](research/competitor-teardown-opencode-2026-12-05.md)); #73 has 35 public developer reports across five repositories and six failure classes ([corpus and method](research/developer-reports-2026-12-05.md)). The three local fixtures are synthetic analogues, not upstream reproductions. Runtime comparison and broader research topics remain open; no Gravitas performance result is claimed. |

## Verification boundaries

The post-merge [main verification run for PR #247](https://github.com/udaysharmadev/Gravitas/actions/runs/50809993667) passed Windows portability, macOS package installation, and the Python 3.9, 3.12, and 3.14 gates on `main` `89596865113641bcbd0f269322adc3e60a6998fd`. Verify Skill and Sync Contributors passed as well.

PR #188 merged at main `118165b` after Verify Skill, GRAVITAS Verify, the Python 3.9/3.12/3.14 matrix, and Windows portability passed. Its provider-free diagnostic ran on PR merge-ref revision `57b42af` in the Python 3.12 job; it measured direct read-only guard, PreToolUse, CLI startup, context, ledger, no-op validator, and full repository indexing. The linked run records 15 samples per metric and 8 for full indexing. PR #186's earlier matrix also reported 810 passing unit/runtime tests per runtime/platform job and 40 offline benchmark tests per Linux job. These are hosted-runner measurements; the no-op validator is not representative of real task validators, and no live host or comparative model run is implied. PR #184's 23 scoped tournament/seeded-verifier tests, compile checks, and whitespace checks remain evidence for that separate slice. The earlier 2026-12-01 full-suite result (`Ran 629 tests in 66.032s`, `OK`, on `23a8b5a`) and checks for PRs #122, #129, #131, and #132 are historical. The integrity regressions include local subprocess lifecycles and provider-mocked benchmark cases. Run the full suite and static gates with:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m unittest discover -s tests
.venv/bin/python benchmarks/runner/audit.py
.venv/bin/python benchmarks/runner/validate.py --episodes benchmarks/results --allow-empty
.venv/bin/python -m py_compile gravitas_cli.py gravitas_init.py plugins/gravitas-antigravity/scripts/*.py
.venv/bin/python .github/scripts/validate_skill.py
.venv/bin/python scripts/check_readme_claims.py
bash scripts/build-native-bundle.sh
```

Passing local tests does not certify an untested host version, a secure
sandbox, or a statistically valid model comparison. Native bundle/source
parity is checked by `tests/test_bundle_manifest.py`. Tests create temporary
local repositories/files and mock provider calls; no paid inference is
needed.

On 2026-12-07, current main `561525c3a08ffadc4629d1b63a42e157b0637092`
also passed a local package exercise: `python -m build --wheel --sdist`
produced a wheel (`SHA-256`
`690d538bc3f8984da7607d737d94064965394b33b73f007ff5c9740ebb4a2752`) and
sdist (`SHA-256`
`d72cfa4ebfd88579ecae7668a8782b60bc8ba056bc905805cf103898279f6011`). The
wheel and sdist were installed in separate clean Python 3.14.6 macOS arm64
virtual environments; `gravitas init --host opencode` returned `ok: true`
and `gravitas doctor` reported installed mode with the expected capability
limitations. These temporary current-source artifacts are not a release
candidate or an archived rollback set, and the run does not cover an upgrade,
repeat install, uninstall, or other OS/Python/host combinations.

PR #154 also has fresh post-merge evidence on main commit 35b8b15: its
contract-bound session recorded the OpenCode fixture test, documentation
consistency check, and full suite as PASS, then Gravitas verify confirmed the
ledger chain and anchor. This is fixture and local-suite evidence, not a live
OpenCode host run.

## Release blockers

1. Verify native validator and delegated child behavior in live Antigravity.
   Extend OpenCode coverage beyond the isolated mock-provider trajectories.
2. Verify clean installed CLI behavior across remaining installation schemes
   and supported Python/OS combinations; exercise upgrade and uninstall paths.
3. Execute real licensed pinned tasks with independently held executable
   validators, retained artifacts, and reproducible configurations.
4. Collect the pre-registered paired study, account for task clustering, and
   review provenance/uncertainty before publishing performance numbers.

The older 2026-10-07 readiness assertions are historical observations, not
current blanket certification. The 2026-11-03 review deliberately downgrades
areas where tests or documentation did not support the broader claim.
