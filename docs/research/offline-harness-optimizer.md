# Offline harness optimizer: design and limits

This research prototype specifies an offline loop for proposing one bounded
harness change from previously recorded failure patterns. It does not run in
the task runtime, call a model, change the default harness, or apply a patch.
Its guardrail helper checks proposal metadata before a separate evaluator is
run; it is not an operating-system sandbox.

## Research basis

Three papers motivate different parts of the design:

- [Meta-Harness](https://arxiv.org/abs/2603.28052) gives its proposer access
  to prior candidates' source, scores, and execution traces. The prototype
  uses the repository's bounded trace-linter patterns as a narrower input.
- [Agentic Harness Engineering](https://arxiv.org/abs/2604.25850) pairs each
  edit with a prediction that is checked against the next round's task
  outcomes. Every proposal here therefore states a prediction before the
  development comparison.
- [Adaptive Auto-Harness](https://arxiv.org/abs/2606.01770) studies harness
  evolution on changing task streams and reports that accumulated artifacts
  alone do not guarantee sustained gains. The loop keeps a pinned baseline
  and evaluates a bounded candidate; a development-set result is not a
  deployment decision.

The source review for this specification covered the arXiv records and
abstracts. It does not reproduce the papers' experiments or transfer their
reported outcomes to GRAVITAS.

## Loop

1. Select one recurring failure pattern from existing trace-linter summaries.
   Keep the input to the optimizer bounded and omit raw tool arguments and
   unrelated session data.
2. Produce exactly one candidate patch. Record its changed paths and a
   falsifiable prediction before evaluation.
3. Run `benchmarks/harness_optimizer_guardrails.py` against the proposed
   paths and the selected task IDs. It rejects protected control paths,
   malformed paths, multiple candidates, unknown development tasks, and any
   holdout overlap.
4. Evaluate baseline and candidate on the same pinned development tasks with
   the same evaluator revision. Record target outcomes, token overhead, and
   regressions in
   [`harness-optimizer-experiment.schema.json`](harness-optimizer-experiment.schema.json).
5. Reject a candidate if its prediction fails, any recorded regression
   appears, or overhead exceeds the declared budget. Otherwise emit
   `review_required`. This prototype has no promotion or patch-application
   operation; a maintainer must assess any follow-up change through the
   normal reviewed contribution process.

Any claim that a harness change
improves runtime outcomes must also pass the repository publication gates: at
least 30 tasks with five valid paired runs each, pinned provenance, task-level
sign-flip testing, and task bootstrap confidence intervals as implemented in
[`compare.py`](../../benchmarks/runner/compare.py) and
[`report.py`](../../benchmarks/runner/report.py). This prototype does not run
that evaluation or make a publication claim. The review path follows the
enforcement boundary discussed in [issue #74](https://github.com/udaysharmadev/Gravitas/issues/74):
this helper reports a disposition, while workspace and merge controls must be
enforced by the surrounding runtime and repository checks.

The metadata record contains only development task IDs and a development
manifest digest. Holdout IDs and results are excluded. The guardrail API
accepts holdout IDs only to check the selection boundary; it does not store or
evaluate them. A separate runner must still enforce the task manifest and
workspace boundary.

## Immutable controls

The prototype rejects candidate changes to these controls and to its own
preflight/schema:

- `.github/workflows/`
- `adapters/opencode/permissions/`
- `adapters/opencode/plugin/gravitas.js`
- `plugins/gravitas-antigravity/hooks.json`
- `plugins/gravitas-antigravity/scripts/evidence_chain.py`
- `plugins/gravitas-antigravity/scripts/gravitas_action.py`
- `plugins/gravitas-antigravity/scripts/gravitas_evidence.py`
- `plugins/gravitas-antigravity/scripts/gravitas_policy.py`
- `plugins/gravitas-antigravity/scripts/gravitas_verify.py`
- `plugins/gravitas-antigravity/scripts/post_invocation.py`
- `plugins/gravitas-antigravity/scripts/post_tool.py`
- `plugins/gravitas-antigravity/scripts/pre_tool.py`
- `plugins/gravitas-antigravity/scripts/repro_runner.py`
- `plugins/gravitas-antigravity/scripts/stop_gate.py`
- `plugins/gravitas-antigravity/scripts/validator_runner.py`
- `schemas/contract.json`
- `schemas/evidence.schema.json`
- `benchmarks/harness_optimizer_guardrails.py`
- `docs/research/harness-optimizer-experiment.schema.json`

This is a conservative candidate-path denylist, not a complete security
boundary. Maintainer-reviewed changes can update it; an external process that
ignores the helper is not constrained by it.

## Worked example (synthetic fixture only)

The trace linter reports repeated instances of `repeated_failed_action`.
One candidate adds a recovery instruction that requires a changed diagnosis
after the same failure recurs. Its prediction is that this pattern will occur
less often on five fixed development traces. The synthetic fixture records
three target failures for the baseline and one for the candidate, with token
overhead of 14% against a 10% budget and no other fixture regression. The
change is rejected because it exceeds the overhead limit despite meeting its
target prediction. The numbers are fixtures for the schema, not a GRAVITAS
performance measurement.

The example record is
[`harness-optimizer-example.json`](harness-optimizer-example.json). Its
placeholder revisions and digests identify it as a schema example, not a
reproducible experiment.
