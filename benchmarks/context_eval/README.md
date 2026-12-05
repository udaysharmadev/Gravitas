# Offline context retrieval diagnostic

This development diagnostic measures whether two file selectors retrieve a
small set of manually selected direct importers of ten Python modules. The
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
The report records micro-precision (relevant selected files / selected files)
and micro-recall (relevant selected files / labeled relevant files), plus
per-case selections, source bytes, and hashes of
the dataset, archive, evaluator, helper, retriever, and license. The archive
has no Git history, so co-change signals are unavailable. Source bytes exclude
the target and mandatory context and are not token counts. Different Python,
Git, platform, or retriever versions may affect reproduction; a shallow
checkout without the pinned commit cannot run this evaluation.

## Recorded local run

The [raw report](result-e6b9a5d.json) was produced with Python 3.14.6 and
Apple Git 2.50.1 using the command above. On ten pinned-repository cases with
32 selected direct-import labels, the ranked selector retrieved 21 relevant
files among 50 selected (micro-precision 0.42; micro-recall 0.65625). The
same-directory baseline retrieved 4 among 50 (0.08 precision; 0.125 recall).
Ranked and baseline reads were 860,679 and 851,770 source bytes. One case
(`CTX-004`) had zero ranked hits, so this fixture also records a failure.

The separate `test_symptom_ranking.py` tests check top-one ranking on thirteen
seeded synthetic scenarios. Neither set is a blind holdout or a model
episode. No solve@12, token reduction, or treatment-vs-control outcome has
been measured. Equal file counts are not equal token budgets, and source
bytes are not token counts.
