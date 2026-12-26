---
name: gravitas-rust
description: >
  GRAVITAS extension for Rust projects. Adds Cargo recon,
  clippy/rustfmt lints, cargo test verification, unsafe-block discipline,
  and common Rust failure modes.
  Load in addition to the base GRAVITAS skill.
triggers:
  - "rust"
  - "cargo"
  - "Cargo.toml"
  - "clippy"
---

# GRAVITAS — Rust Extension

Extends the base GRAVITAS skill with Rust-specific patterns.
Load `skills/gravitas/SKILL.md` first, then this file.

---

## Rust Recon Additions

```
□ Cargo.toml / Cargo.lock — crate metadata, workspace members, feature flags
□ src/lib.rs / src/main.rs — public API vs binary entrypoints
□ tests/ — integration tests and fixtures
□ clippy.toml / rustfmt.toml — lint and formatting policy
□ unsafe blocks — locate existing `unsafe` usage and invariants
```

---

## Rust Verification Chain

```bash
# Full chain — in this order
cargo fmt --check                        # formatting check
cargo clippy --all-targets -- -D warnings # strict lints
cargo test --all-targets                 # unit, integration, and doc tests
```

---

## Rust-Specific Rules

1. **No new `unsafe` without a `// SAFETY:` comment:** state the exact invariant the compiler cannot check.
2. **Avoid `.unwrap()` / `.expect()` in production paths:** propagate errors with `?` or handle them explicitly.
3. **Test feature combinations:** if `Cargo.toml` defines optional features, verify `--all-features` or `--no-default-features` when relevant.
4. **Never silence compiler/clippy warnings globally:** fix the root cause or scope `#[allow(...)]` narrowly with a reason.
