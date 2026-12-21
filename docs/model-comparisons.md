# Model Comparison Policy

Model routing is a hypothesis until benchmarked. Gravitas does not hardcode a preferred model from marketing benchmarks.

Comparisons must hold task, repository commit, effort class, Antigravity version, Gravitas version, validator, and run count constant. Publish raw valid and failed episodes. Provider or tool outages are `INVALID` and excluded from solve-rate denominators.

Use paired outcomes with task-level resampling for solve-rate intervals and task-level sign-flip tests. Episode-level McNemar values are unadjusted for repeated runs within tasks. Wilson intervals for descriptive rates and bootstrap intervals for token and latency deltas require an appropriate sampling design. Do not claim parity or superiority from overlapping intervals or fewer than the declared runs.
