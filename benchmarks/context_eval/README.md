# Offline context retrieval diagnostic

This development diagnostic measures whether two file selectors retrieve a
small set of manually selected direct importers of five Python modules. The
fixture uses the MIT-licensed Gravitas revision named in `cases.json`; the
runner checks each public label against the archived source using Python's
AST. The labels are **not exhaustive**, the cases come from one repository,
and they were selected after the current retriever existed. This is not a
blind holdout, model episode, or publication-eligible performance comparison.

Run from a checkout that already contains the pinned Git commit:

```bash
python benchmarks/runner/context_eval.py --repo . --limit 5 > context-result.json
```

The command uses `git archive`, extracts into a temporary directory, and
compares the current `gravitas_repo.py` ranking with alphabetically ordered
files in the target's directory. Both select at most five files per case.
It records per-case selections, selected labels, source bytes, and hashes of
the dataset, archive, evaluator, helper, retriever, and license. The archive
has no Git history, so co-change signals are unavailable. Source bytes exclude
the target and mandatory context and are not token counts. Different Python,
Git, platform, or retriever versions may affect reproduction; a shallow
checkout without the pinned commit cannot run this evaluation.

## Recorded local run

The [raw report](result-e6b9a5d.json) was produced with Python 3.14.6 and
Apple Git 2.50.1 using the command above. Across the 19 selected labels,
ranked retrieval found 8 and the same-directory baseline found 2. One case
(`CTX-004`) had zero ranked hits and one baseline hit. The selectors read
541,900 and 651,466 source bytes respectively. These counts describe only
this public fixture; equal file counts are not equal token budgets, and they
do not establish general improvement or a model outcome.
