# Gravitas 5.0 release readiness

**Status: draft; no release is approved or published.** This checklist records the release gates for the 5.0 milestone and the evidence needed to close them.

Reviewed against `main` at `561525c3a08ffadc4629d1b63a42e157b0637092` (2026-12-07). For current evidence and limitations, see the [production-readiness board](production-readiness.md) and [implementation status](roadmap/implementation-status.md).

## Version recommendation

`pyproject.toml` currently declares `4.0.0`; the changelog's latest release entry is also `4.0.0`. The compatibility review against `v4.0.0-rc.1` found a stricter completion-evidence contract: old validator PASS records without current command, contract, and source-snapshot bindings are not completion-grade after upgrade. The session migration path is documented below. This is a deliberate evidence-interface change, so recommend `5.0.0` for the eventual release. Keep the package version unchanged until a release candidate passes the checklist.

The repository currently has no GitHub Releases entry or final `v4.0.0` tag; only `v4.0.0-rc.1` is tagged. The previous changelog entry is not, by itself, a verified rollback artifact.

## Go/no-go checklist

- [x] Record the current package version and an unreleased changelog summary.
- [x] Keep comparative-performance and host-compatibility claims bounded by the evidence on the [readiness board](production-readiness.md).
- [x] PR #189's completion-gate behavior passed review and required checks; it merged to `main` as `11cf1376ea1e248a2c336be2c1fa2fa4bc6c702d`.
- [ ] Verify Native hooks, delegated sessions, and completion behavior in a live Antigravity version.
- [ ] Verify OpenCode V1.18.23 and V1.18.29 in live hosts. A local OpenCode 2.2.5 CLI trajectory through a loopback mock provider exercised a read, edit, missing-file error, and outside-scope denial. Broader V2 and real-provider behavior remain unverified; see the [readiness board](production-readiness.md).
- [ ] Run fresh install, upgrade, repeat-install, and uninstall checks on the declared OS/Python/host matrix using the release candidate wheel, sdist, and generated bundle. A current-source bundle passed isolated install, repeat-install, and uninstall on agy 1.4.9. The current-source `4.0.0` wheel and sdist from `561525c3a08ffadc4629d1b63a42e157b0637092` also installed in separate clean Python 3.14.6 macOS arm64 virtual environments; OpenCode init and doctor passed. This does not cover an upgrade, repeat install, uninstall, or the release-candidate matrix; see the [production-readiness evidence](production-readiness.md#verification-boundaries).
- [ ] Reproduce the pinned BF-006 baseline and known valid fix from the release candidate; retain the environment and artifact hashes. Current-source offline evaluation reproduced the baseline failures and a scoped reference fix passing all four criteria, with its episode retained under the task.
- [ ] Complete the registered paired evaluation work (#67, #79, #81) under an explicitly declared model budget, or keep the 5.0 comparative-improvement claim and release milestone open.
- [x] Compare the supported CLI, contract, evidence, host, and Python interfaces with `v4.0.0-rc.1`; document the evidence-format compatibility boundary and session migration path in the [migration guide](migration-guide.md).
- [ ] Produce and verify rollback artifacts before tagging: exact source commit, wheel/sdist, and Native bundle with hashes. The local current-source package hashes are recorded in the readiness board, but the temporary artifacts are not archived as a restorable rollback set.
- [ ] Obtain explicit release approval before creating a tag or publishing packages.

Passing unit tests or CI alone does not satisfy the live-host, comparative-evaluation, installation-matrix, or rollback-artifact gates.

## Migration notes

- **Core skill:** the documented project install, update, and remove commands remain in [install.md](install.md). Keep project-specific instructions and back them up before upgrading.
- **Native plugin:** rebuild the checked-in bundle, install that exact directory, and run `agy plugin validate` and `agy plugin list`. To remove it, run `agy plugin uninstall gravitas-native`.
- **OpenCode:** run `gravitas init --host opencode` and follow the manual validator workflow; OpenCode does not provide an automatic Stop completion gate.
- **Python:** the package currently supports Python `>=3.9`. Do not raise the minimum without a separately tested support-policy change.
- **Session data:** back up `.gravitas`, then run `gravitas migrate --root <project>` for safe legacy session-contract conversions. Keep old ledgers, but rerun required validators because historical PASS records do not satisfy the current completion-evidence contract. See the [migration guide](migration-guide.md).

Use the [migration guide](migration-guide.md) and [host capability reference](hosts.md) for current setup behavior. Confirm their commands against the release candidate before publication.

## Rollback procedure

At release cut, archive the exact source commit, built wheel and sdist, generated Native bundle, dependency versions, and SHA-256 digests. Test reinstalling those artifacts in a clean environment. The previous `4.0.0` changelog entry does not identify a published wheel or bundle, so a release must not rely on it as a rollback target until those artifacts are verified.

If a release regression occurs:

1. Stop further rollout and retain the failing environment, logs, and evidence ledgers.
2. Disable Native hooks with `agy plugin uninstall gravitas-native` if they are causing unsafe or blocking behavior.
3. Restore the previously verified package and Native bundle artifacts; restore project configuration from the pre-release backup.
4. Keep `.gravitas` session records unchanged. Run `gravitas doctor`, validate the restored bundle, and verify retained evidence before resuming work.
5. Revert the release through a reviewed GitHub revert PR and rerun the release checks. Do not force-push the protected branch.

Do not publish a release until a previous artifact set has been verified as restorable.
