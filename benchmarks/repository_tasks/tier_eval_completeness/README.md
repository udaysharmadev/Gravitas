# Seeded repository task: tier-eval completeness (`BF-006`)

This seeded task pins `udaysharmadev/Gravitas` at MIT-licensed commit
[`00812db74957102ee66c9ad25a37156a94914646`](https://github.com/udaysharmadev/Gravitas/commit/00812db74957102ee66c9ad25a37156a94914646),
before PR #126 fixed incomplete, duplicate, and silently passing evaluations in
`benchmarks/runner/tier_eval.py`.

- **Task spec**: [`eval/tasks/BF-006.yaml`](../../../eval/tasks/BF-006.yaml)
- **Registry entry**: [`benchmarks/tasks-registry.json`](../../tasks-registry.json) (`BF-006`, `holdout: false`, lane `L1` `isolated-bug-fix`)
- **Provenance & digests**: [`task.json`](task.json) (`MIT`, `LICENSE` SHA-256 verified)
- **Hidden validator**: [`validator.py`](validator.py) (excluded from archived solver worktrees; SHA-256 recorded as `hidden_validator_hash`)
- **Recorded baseline artifact**: [`baseline-episode.json`](baseline-episode.json)
- **Recorded known-valid-fix artifact**: [`known-valid-fix-episode.json`](known-valid-fix-episode.json)

## 1:1 Criterion-to-Validator Mapping

| Criterion | Validator ID | Scope |
|---|---|---|
| `AC-001` | `VAL-AC-001` | `evaluate()` rejects missing, unexpected, or invalid-level predictions with `ValueError` and passes complete valid predictions |
| `AC-002` | `VAL-AC-002` | `tier_eval.py --predictions` CLI rejects duplicate case IDs and invalid/malformed prediction rows with a non-zero exit code |
| `AC-003` | `VAL-AC-003` | `tier_eval.py --predictions` CLI exits non-zero when `passed` is `false` and `0` when `passed` is `true` |
| `AC-004` | `VAL-REGRESSION-001` | Named regression suite `tests/test_bench_infra.py` passes with zero regressions |

## Reproduce

Requires a local Git checkout containing commit `00812db74957102ee66c9ad25a37156a94914646` and Python >=3.9 with `PyYAML` and `jsonschema`:

```bash
# Reproduce baseline failure and inspect emitted schema-valid episode JSON (exits 1 on baseline)
python benchmarks/repository_tasks/tier_eval_completeness/reproduce.py --repo .

# Or prepare an isolated solver worktree, edit benchmarks/runner/tier_eval.py, and evaluate it:
python benchmarks/repository_tasks/tier_eval_completeness/reproduce.py prepare --repo . --workspace /tmp/bf006-candidate
python benchmarks/repository_tasks/tier_eval_completeness/reproduce.py evaluate --repo . --workspace /tmp/bf006-candidate
```

`baseline-episode.json` records the baseline reproduction output (`AC-001`..`AC-003` `FAIL`, `AC-004` `PASS`, `functional_solve: false`, `hidden_validator_hash` recorded with zero validator source or canary leakage).

To replay the recorded reference-fix evaluation from the pinned archive:

Run these commands from the repository root in an environment with the
project dependencies installed (for example, `python -m pip install -e .`).

```bash
python benchmarks/repository_tasks/tier_eval_completeness/reproduce.py prepare \
  --repo . --workspace /tmp/bf006-reference
git diff 00812db74957102ee66c9ad25a37156a94914646 \
  72f18c5aa12593aa00c207214ec9977536f6d4ad -- \
  benchmarks/runner/tier_eval.py | patch -p1 -d /tmp/bf006-reference
python benchmarks/repository_tasks/tier_eval_completeness/reproduce.py evaluate \
  --repo . --workspace /tmp/bf006-reference \
  --configuration historical-fix-72f18c5 \
  --output /tmp/bf006-reference-episode.json
```

The reference candidate changes only the declared target and passes `AC-001`..`AC-004`.
This is an offline correctness check against a public historical patch, not a model run.

## Oracle Audit

- **Narrow check**: `validator.py` calls only the pre-existing `load_cases()` and `evaluate()` entrypoints and the `--predictions` CLI; it does not import unstated helper names (`load_predictions`, `LEVELS`), assert error-message wording, or require a specific non-zero exit code (`1` vs `2`). Verified by an independent valid patch using renamed internal symbols (`parse_prediction_rows`, `VALID_TIERS`).
- **Wide check**: All four `success_criteria` items (`AC-001`–`AC-004`) map 1:1 to named validators, and regression checking is explicitly scoped to `tests/test_bench_infra.py`.
- **Mutation test**: Verified in `tests/test_bf006_task.py` against two wrong-but-plausible mutants (omitting duplicate-ID rejection in CLI -> `VAL-AC-002` fails; omitting non-zero CLI exit on threshold failure -> `VAL-AC-003` fails), an independent renamed-identifier fix (passes), and the historical fix `72f18c5aa12593aa00c207214ec9977536f6d4ad` (passes).
- **Contamination hygiene & limits**: Canary `gravitas-bench-canary-4d1388b6-37e0-4e71-9d11-b55b8a6ba7ef` appears only in `eval/tasks/BF-006.yaml` and `validator.py` and is verified absent from materialized solver worktrees and `baseline-episode.json`. No gold patch is committed. Because all repository files are public in Git, this task is a seeded reproducible development fixture, not a secret holdout or OS sandbox.
