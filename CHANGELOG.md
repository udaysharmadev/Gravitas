# Changelog

All notable user-facing changes to Gravitas are documented here.

## Unreleased — 5.0 readiness milestone

This is a summary of merged development work, not a release. The package version remains `4.0.0`; no `5.0.0` version or release is published.

- Added task-conditioned repository context, progressive disclosure, durable task reminders, and bounded failure-guided recovery.
- Added impact-aware verification, validator-bound completion receipts, and stricter freshness and benchmark-integrity checks.
- Added bounded Antigravity child-session contracts and evidence handoff, plus OpenCode V1 lifecycle fixtures.
- Added the pinned, MIT-licensed BF-006 repository development fixture, a replayable known-valid reference episode, and offline candidate-tournament diagnostics.
- Added safe migration of shell-free legacy validator commands to argv arrays; commands requiring shell interpretation remain flagged for manual migration.
- Recorded provider-free runtime-overhead measurements. They do not establish model-quality gains, task-level savings, or live-host performance.
- Selected `gravitas-agent-runtime` as the candidate Python distribution name while preserving the `gravitas` CLI command; no PyPI release is published.
- Added macOS 15 arm64 wheel/sdist install, repeat-install, and uninstall coverage to CI.

See the [5.0 release-readiness checklist](docs/release-readiness.md) for migration guidance, open gates, and rollback steps.

## 4.0.0 — 2026-09-11

- Added a portable Agent Skill and optional Antigravity runtime.
- Added task contracts, conversation-scoped sessions, read-before-write checks,
  action locking, completion gates, and recovery state.
- Added GravitasBench schemas, runner scaffolding, fixture validation, and a
  public release audit.
- Added the `gravitas` CLI for runtime diagnostics, validator execution, ledger
  verification, session status, and retention cleanup.
- Bound completion evidence to contract-declared validators, criteria, commands,
  exit codes, repository snapshots, and tamper-evident hash-linked records.

## Release policy

Gravitas publishes only claims supported by reproducible evidence. Comparative
model-performance results remain unpublished until matched benchmark episodes,
validators, and analysis artifacts are available.
