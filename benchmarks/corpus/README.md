# GravitasBench v1 Corpus
This directory describes the planned benchmark corpus, divided into 10 lanes
(L1-L10). The current task specifications are drafts, not a production corpus.

Harvesting: use `benchmarks/runner/harvest.py` against a pinned, licensed
checkout. The script requires a license file and records the checkout's commit;
that alone does not establish redistribution rights. It emits a task draft and
public-criteria digest, and can separately hash an actual validator file outside
the checkout. No existing HARV draft has an executable validator attached.
The runner still uses synthetic fixtures; executing real OSS repositories and
independently held validators remains unimplemented. Holdout discipline follows
`benchmarks/manifest.yaml`.
One separate, public [offline repository fixture](../repository_tasks/evidence_freshness/README.md)
exercises a pinned historical Gravitas bug without inference; it is not a
blind holdout or a registered model-comparison task. A seeded reproducible
repository task for `BF-006` lives under
[tier_eval_completeness](../repository_tasks/tier_eval_completeness/README.md).
Current registry: 31 specs + 5 NEG + 5 TRAP + 8 HARV = 49 task YAMLs in `eval/tasks/`.
