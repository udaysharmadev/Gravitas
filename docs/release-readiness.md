# Gravitas 5.0 release readiness

**Status: draft; no release is approved or published.** This checklist records the release gates for the 5.0 milestone and the evidence needed to close them.

Reviewed against `main` at `c945a3c36b3f58ff3979c7532cfbce9665454773` (2026-12-14), including the adoption snapshot in PR #216, release-update check in PR #217, readiness-index syncs in PRs #218 and #219, package distribution identity in PR #220, macOS artifact installation evidence in PRs #221 and #222, and the installed-version update fix in PR #223. For current evidence and limitations, see the [production-readiness board](production-readiness.md) and [implementation status](roadmap/implementation-status.md).

## Version recommendation

`pyproject.toml` currently declares `4.0.0`; the changelog's latest release entry is also `4.0.0`. The compatibility review against `v4.0.0-rc.1` found a stricter completion-evidence contract: old validator PASS records without current command, contract, and source-snapshot bindings are not completion-grade after upgrade. The session migration path is documented below. This is a deliberate evidence-interface change, so recommend `5.0.0` for the eventual release. Keep the package version unchanged until a release candidate passes the checklist.

The repository currently has no GitHub Releases entry or final `v4.0.0` tag; only `v4.0.0-rc.1` is tagged. The previous changelog entry is not, by itself, a verified rollback artifact.

## Go/no-go checklist

- [x] Record the current package version and an unreleased changelog summary.
- [x] Keep comparative-performance and host-compatibility claims bounded by the evidence on the [readiness board](production-readiness.md).
- [x] PR #189's completion-gate behavior passed review and required checks; it merged to `main` as `11cf1376ea1e248a2c336be2c1fa2fa4bc6c702d`.
- [x] Select `gravitas-agent-runtime` as the candidate PyPI distribution name in PR #220 while keeping the `gravitas` CLI command. Clean wheel/sdist installation and uninstall checks passed on Ubuntu and Windows in PR #220; PR #221's [verification run](https://github.com/udaysharmadev/Gravitas/actions/runs/49106006002) also passed them on macOS 15 arm64 with Python 3.14.
- [x] Fix `gravitas update` to read installed metadata from the renamed distribution in PR #223. Seven focused update-command tests passed; the post-merge [main verification run](https://github.com/udaysharmadev/Gravitas/actions/runs/49145181742) passed Windows portability, Python 3.9/3.12/3.14, and macOS package jobs.
- [ ] Confirm the candidate name is available on PyPI and verify its published first-install and upgrade path before the release candidate. On 2026-12-13, the [candidate PyPI JSON endpoint](https://pypi.org/pypi/gravitas-agent-runtime/json) returned 404, so no project was registered at check time; this does not reserve the name and must be rechecked before the release candidate. The existing [PyPI project named `gravitas`](https://pypi.org/project/gravitas/) is an unrelated spherical-harmonics gravity package linked to [another source repository](https://github.com/liamrobinson1/gravitas); never install or uninstall that project as GRAVITAS.
- [ ] Verify Native hooks, delegated sessions, and completion behavior in a live Antigravity version.
- [ ] Verify broader OpenCode behavior in live hosts. Loopback mock-provider runs on 1.18.23, 1.18.29, and 2.2.5 exercised a read, edit, missing-file error, and outside-scope denial. Real providers and more complex event sequences remain unverified. See the [readiness board](production-readiness.md).
- [ ] Run fresh install, upgrade, repeat-install, and uninstall checks on the declared OS/Python/host matrix using the release candidate wheel, sdist, and generated bundle. PR #210's [verification run](https://github.com/udaysharmadev/Gravitas/actions/runs/48965980502) passed clean dependency-resolving wheel and sdist installs on Ubuntu Python 3.9/3.12/3.14 and Windows Python 3.12. PR #212's [verification run](https://github.com/udaysharmadev/Gravitas/actions/runs/49004747234) passed on the same matrix; it repeats the install of each artifact and checks that uninstall removes its files. The repeat install uses the same artifact and does not establish an upgrade from an older release. PR #221's [verification run](https://github.com/udaysharmadev/Gravitas/actions/runs/49106006002) also passed the current-source wheel/sdist lifecycle helper on macOS 15 arm64 with Python 3.14. The pre-release baseline has a local macOS package and Native install exercise documented below. Upgrade, actual release-candidate artifacts, and the full host matrix remain open.
- [ ] Reproduce the pinned BF-006 baseline and known valid fix from the release candidate; retain the environment and artifact hashes. Current-source offline evaluation reproduced the baseline failures and a scoped reference fix passing all four criteria, with its episode retained under the task.
- [ ] Complete the registered paired evaluation work (#67, #79, #81) under an explicitly declared model budget, or keep the 5.0 comparative-improvement claim and release milestone open.
- [x] Compare the supported CLI, contract, evidence, host, and Python interfaces with `v4.0.0-rc.1`; document the evidence-format compatibility boundary and session migration path in the [migration guide](migration-guide.md).
- [ ] Retain the verified rollback artifacts in durable storage and repeat the rollback from the actual release candidate before tagging. A local restore from the pre-release baseline succeeded on macOS.
- [ ] Obtain explicit release approval before creating a tag or publishing packages.

Passing unit tests or CI alone does not satisfy the live-host, comparative-evaluation, installation-matrix, or rollback-artifact gates.

The package lifecycle check now also builds a local wheel from pinned source
`d10117b48053cd9dc1d39c1b6c53678d5320df72`, removes that distribution before
installing each current artifact, and restores the baseline afterward. This
tests the distribution rename without fetching the unrelated PyPI `gravitas`
package. The local macOS run passed for both wheel and sdist; CI runs the same
check across its package matrix. This is a source baseline, not a published
release or a 5.0 release candidate.

## Migration notes

- **Core skill:** the documented project install, update, and remove commands remain in [install.md](install.md). Keep project-specific instructions and back them up before upgrading.
- **Native plugin:** rebuild the checked-in bundle, install that exact directory, and run `agy plugin validate` and `agy plugin list`. To remove it, run `agy plugin uninstall gravitas-native`.
- **OpenCode:** run `gravitas init --host opencode` and follow the manual validator workflow; OpenCode does not provide an automatic Stop completion gate.
- **Python:** the package currently supports Python `>=3.9`. Do not raise the minimum without a separately tested support-policy change.
- **Session data:** back up `.gravitas`, then run `gravitas migrate --root <project>` for safe legacy session-contract conversions. Keep old ledgers, but rerun required validators because historical PASS records do not satisfy the current completion-evidence contract. See the [migration guide](migration-guide.md).

Use the [migration guide](migration-guide.md) and [host capability reference](hosts.md) for current setup behavior. Confirm their commands against the release candidate before publication.

## Rollback procedure

At release cut, archive the exact source commit, built wheel and sdist, generated Native bundle, dependency versions, and SHA-256 digests. Test reinstalling those artifacts in a clean environment. The previous `4.0.0` changelog entry does not identify a published wheel or bundle, so a release must not rely on it as a rollback target until those artifacts are verified.

On 2026-12-09, the wheel built from `v4.0.0-rc.1` installed into a disposable
environment, but `gravitas doctor` failed to import `evidence_chain` because
the wheel omits the runtime module. Use a verified baseline for the package
rollback. Both source revisions declare `4.0.0`, so the check used explicit
artifact paths and `pip install --force-reinstall`.

The local baseline exercise used
`d10117b48053cd9dc1d39c1b6c53678d5320df72` on macOS arm64 with Python
3.14.6 and agy 1.4.9. Replacing the older wheel with the baseline wheel,
reinstalling the baseline wheel, and installing the baseline sdist each
restored installed-mode doctor checks. Uninstall removed the console script
and packaged evidence module. The Native bundle passed strict validation,
install, replacement, uninstall, and reinstall. Restoring the archived
wheel and extracting and installing the archived Native bundle also passed.
This exercise did not start live Native hooks or use a 5.0 release candidate.

| Local artifact | SHA-256 |
|---|---|
| Source archive | `fb1b2d322d4752157776d452bd65ef102bd62119d8a0ae43f52183dbdc5e8aa1` |
| Native bundle archive | `59c6299ff9e512ba89e015aedb4cd7679998e90f9c394c075e34aec49e840c4e` |
| Wheel | `e462a0843ae1805c2af51f85d0bc27aed04e55c9a9b99197e5b094cb1525faba` |
| Source distribution | `47195c844a4c02130e97fc031f2887a59bca5fbdbacf30b819c8a1cc1a8b54fe` |
| Runtime dependency snapshot | `0d3f5d36e65541547dbb1da089d4144812b5941ec42eb28c799ee35b22452540` |

If a release regression occurs:

1. Stop further rollout and retain the failing environment, logs, and evidence ledgers.
2. Disable Native hooks with `agy plugin uninstall gravitas-native` if they are causing unsafe or blocking behavior.
3. Restore the previously verified package and Native bundle artifacts; restore project configuration from the pre-release backup.
4. Keep `.gravitas` session records unchanged. Run `gravitas doctor`, validate the restored bundle, and verify retained evidence before resuming work.
5. Revert the release through a reviewed GitHub revert PR and rerun the release checks. Do not force-push the protected branch.

Do not publish a release until a previous artifact set has been verified as restorable.
