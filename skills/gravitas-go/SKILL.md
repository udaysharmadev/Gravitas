---
name: gravitas-go
description: >
  GRAVITAS extension for Go projects. Adds Go-specific recon,
  go vet/staticcheck lint, race-detector testing, error-handling discipline,
  and common Go failure modes.
  Load in addition to the base GRAVITAS skill.
triggers:
  - "go"
  - "golang"
  - "go.mod"
  - "go test"
---

# GRAVITAS — Go Extension

Extends the base GRAVITAS skill with Go-specific patterns.
Load `skills/gravitas/SKILL.md` first, then this file.

---

## Go Recon Additions

```
□ go.mod / go.sum — module path, Go version, direct dependencies
□ cmd/ / internal/ / pkg/ — binary entrypoints vs internal packages
□ *_test.go — table-driven test conventions and testhelpers
□ .golangci.yml — configured linters and severity rules
□ Makefile / Taskfile — project-standard build and test targets
```

---

## Go Verification Chain

```bash
# Full chain — in this order
gofmt -l .                               # formatting check (empty output = clean)
go vet ./...                             # static correctness checks
go test -race -count=1 ./...             # tests with race detector, no test cache
```

---

## Go-Specific Rules

1. **Always check returned `error` values:** never silently discard errors with `_` unless explicitly justified.
2. **Wrap errors with context:** use `fmt.Errorf("...: %w", err)` so `errors.Is` / `errors.As` keep working.
3. **Avoid test-cache false passes:** run `go test -count=1 ./...` when verifying fixes.
4. **Concurrency safety:** verify goroutine/channel/map changes under `-race` before claiming done.
