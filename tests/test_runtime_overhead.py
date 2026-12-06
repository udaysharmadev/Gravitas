import unittest
from contextlib import redirect_stderr
from io import StringIO

from benchmarks.diagnostics.runtime_overhead import parse_args, summarize_samples


class RuntimeOverheadTests(unittest.TestCase):
    def test_summary_reports_interpolated_percentiles(self):
        summary = summarize_samples([1.0, 2.0, 3.0, 4.0])
        self.assertEqual(summary["p50_ms"], 2.5)
        self.assertEqual(summary["p95_ms"], 3.85)
        self.assertEqual(summary["samples"], 4)

    def test_summary_rejects_empty_or_negative_samples(self):
        for values in ([], [1.0, -0.1]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                summarize_samples(values)

    def test_argument_bounds(self):
        self.assertEqual(parse_args(["--samples", "5"]).samples, 5)
        self.assertEqual(parse_args(["--large-repo-samples", "3"]).large_repo_samples, 3)
        for argv in (["--samples", "4"], ["--warmups", "101"], ["--large-repo-samples", "2"]):
            with self.subTest(argv=argv), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                parse_args(argv)
