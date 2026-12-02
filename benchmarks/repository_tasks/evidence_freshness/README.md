# Offline repository fixture: evidence freshness

This development fixture uses Gravitas itself at commit
`0e78b86a5d05db5758e107b684f6f2af3fe7e956`, before the historical fix for
malformed write timestamps. The checkout includes its MIT license. The task
and expected artifact digests are in [task.json](task.json); the separately
authored evaluator is [validator.py](validator.py).

The task is to prevent a write with a missing or invalid timestamp from
leaving validator evidence fresh, while preserving correct decisions for
well-formed timestamps. The candidate may change only
`plugins/gravitas-antigravity/scripts/gravitas_evidence.py`.

## Reproduce offline

Use a local Git checkout containing the pinned commit, Python 3.14.6, and the
versions in [requirements.txt](requirements.txt). Installing those dependencies
may require network access or a pre-populated package cache. The evaluation
itself needs no network or model API.

```sh
python -m pip install -r benchmarks/repository_tasks/evidence_freshness/requirements.txt
python benchmarks/runner/repository_fixture.py reproduce \
  --repo . \
  --output benchmarks/repository_tasks/evidence_freshness/reproduction.json
case_dir="$(mktemp -d)"
python benchmarks/runner/repository_fixture.py prepare --repo . --workspace "$case_dir/candidate"
python benchmarks/runner/repository_fixture.py evaluate --repo . --workspace "$case_dir/candidate"
```

The `reproduce` command saves the offline baseline report at
[`reproduction.json`](reproduction.json). It returns success only when the
pinned buggy baseline fails acceptance while the historical regression suite
passes. The artifact is an offline fixture reproduction, not a solver episode;
it records `model_trajectory: null`, `holdout: false`, and
`release_eligible: false`. Captured output replaces local paths with stable
placeholders and test-run elapsed times with `<elapsed>`; it reports no
performance timings.

The unmodified baseline exits 1: acceptance fails and the historical
`test_verification.py` regression suite passes. Edit the allowed file in the
candidate directory and run the evaluation command again. It exits 0 only when
both acceptance and regression pass, and exits 2 for invalid setup or scope
violations. The JSON records the base commit, archive and validator hashes,
candidate target hash, interpreter version, and observed check results.
It also reports dependency versions and whether they match the documented
environment; a mismatch does not automatically change the behavioral result.
Each evaluation reruns acceptance and regression checks on a fresh pinned
baseline and the candidate with the same commands. It rejects the run if the
baseline does not reproduce the expected acceptance-test failure. The report
includes both sets of outputs, the regression-suite and runner hashes, and a
whole-suite comparison. If both regression runs fail, the result is marked
unattributed: suite-level outcomes do not establish whether the same tests
failed or whether any failure was caused by the patch.

The evaluator compares all files and permissions to a fresh archive of the
pinned commit before execution and rejects changes outside the allowed target.
It rejects symlinks, special files, and unsafe archive entries; it also checks
the license, original target, and evaluator digests. It does not modify the
source checkout. Use a disposable workspace and trusted candidate code:
running a validator or regression test executes code with the user's rights.

## Evidence and limits

On 2026-11-29, the baseline failed acceptance while all 23 historical
regression tests passed. The historical fix and a different valid change each
passed both checks. The automated integration test repeats these checks when
the local Git history contains the pinned base and historical fix; shallow
checkouts skip that integration test. The GRAVITAS Verify CI workflow fetches
full history and checks these commits before running the suite, so a missing
fixture revision fails the job instead of silently skipping the integration.

The evaluator file and task are public in this repository. The canary is a
leakage marker, not a secret. Both are excluded from the archived candidate
workspace and the evaluator runs after candidate preparation, but this is
**not a secret holdout or an OS sandbox**: a solver with access to the source
checkout, internet, or unrestricted local files can inspect them. No model,
agent trajectory, paired comparison, or publication-eligible result is
produced. Use independently controlled evaluator custody and a restricted
solver environment before attempting a blind study.
