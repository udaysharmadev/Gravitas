"""Deterministic development fixtures for symptom-conditioned retrieval."""
import sys
import hashlib
import os
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).parents[1] / "plugins" / "gravitas-antigravity" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from gravitas_repo import context_for, get_index, rank_related, scout_context


# Each task has one relevant file and a distractor with the same graph signals.
# The symptom names a function observed at failure, with no relevant file path.
CASES = (
    (
        "checkout.py",
        "Payment processing fails in settle_invoice",
        "provider.py",
        {
            "checkout.py": "def submit_order(order):\n    return order.total\n",
            "audit.py": (
                "from checkout import submit_order\n"
                "def record_checkout(order):\n    return {'total': submit_order(order)}\n"
            ),
            "provider.py": (
                "from checkout import submit_order\n"
                "def settle_invoice(order, gateway):\n    return gateway.charge(submit_order(order))\n"
            ),
        },
    ),
    (
        "backups.py",
        "Scheduled pruning crashes trying to rotate segments",
        "writer.py",
        {
            "backups.py": "def read_archives(store):\n    return store.list_archives()\n",
            "catalog.py": (
                "from backups import read_archives\n"
                "def index_snapshot(store):\n    return sorted(read_archives(store))\n"
            ),
            "writer.py": (
                "from backups import read_archives\n"
                "def rotate_segments(store):\n    return store.remove(min(read_archives(store)))\n"
            ),
        },
    ),
    (
        "events.py",
        "Corrupt payload raises from parser.DECODE_BATCH()",
        "decoder.py",
        {
            "events.py": "def read_events(log):\n    return log.readlines()\n",
            "decoder.py": (
                "import json\nfrom events import read_events\n"
                "def decode_batch(log):\n    return [json.loads(line) for line in read_events(log)]\n"
            ),
            "formatter.py": (
                "from events import read_events\n"
                "def render_event(log):\n    return ''.join(read_events(log))\n"
            ),
        },
    ),
)


class SymptomRankingTests(unittest.TestCase):
    def make_root(self, sources):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for name, source in sources.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")
        return root

    def make_index(self, sources):
        return get_index(self.make_root(sources), refresh=False)

    def test_seeded_top_one_precision_and_recall(self):
        selections = {"baseline": [], "symptom": []}
        for target, symptom, relevant, sources in CASES:
            with self.subTest(target=target):
                index = self.make_index(sources)
                baseline = rank_related(index, target)
                prompted = rank_related(index, target, symptom=symptom)
                self.assertEqual(prompted, rank_related(index, target, symptom=symptom))
                self.assertEqual(prompted[0]["path"], relevant)
                self.assertIn("matches-symptom-symbol", prompted[0]["reasons"])
                selections["baseline"].append((baseline[0]["path"], relevant))
                selections["symptom"].append((prompted[0]["path"], relevant))

        for method, expected_hits in (("baseline", 1), ("symptom", 3)):
            with self.subTest(method=method):
                hits = sum(selected == relevant for selected, relevant in selections[method])
                retrieved = len(selections[method])
                labels = len(CASES)
                self.assertEqual(retrieved, len(CASES))
                self.assertEqual(hits / retrieved, expected_hits / len(CASES))
                self.assertEqual(hits / labels, expected_hits / len(CASES))

    def test_seeded_top_one_localization_on_ten_additional_tasks(self):
        symbols = (
            "refresh_cache", "formatDiagnostic", "RetryQueue", "decode_batch",
            "write_record", "recover_state", "parseHTTPResponse", "load_manifest",
            "validate_contract", "flush_pending_events",
        )
        baseline_hits = 0
        symptom_hits = 0
        for symbol in symbols:
            with self.subTest(symbol=symbol):
                index = self.make_index({
                    "target.py": "def changed_entry():\n    return 1\n",
                    "a_distractor.py": (
                        "from target import changed_entry\n"
                        "def unrelated():\n    return changed_entry()\n"
                    ),
                    "z_relevant.py": f"def {symbol}():\n    return None\n",
                })
                baseline = rank_related(index, "target.py")
                prompted = rank_related(index, "target.py", symptom=f"failure in {symbol}")
                baseline_hits += baseline[0]["path"] == "z_relevant.py"
                symptom_hits += prompted[0]["path"] == "z_relevant.py"
        self.assertEqual((baseline_hits, symptom_hits), (0, 10))

    def test_scout_hard_caps_line_ranges_and_reports_hashes_and_drops(self):
        lines = ["def changed_entry():", "    return 1"] + [f"# line {n}" for n in range(10)]
        root = self.make_root({
            "target.py": "\n".join(lines) + "\n",
            "consumer.py": "from target import changed_entry\nchanged_entry()\n",
        })

        result = scout_context(root, ["target.py"], symptom="changed_entry failed", budget_lines=5)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["line_budget"],
                         {"requested": 5, "used": 5, "remaining": 0, "enforced": True})
        self.assertLessEqual(sum(item["lines"] for item in result["files"]), 5)
        target = next(item for item in result["files"] if item["path"] == "target.py")
        self.assertEqual(target["lines"], 5)
        self.assertEqual(target["sha256"], hashlib.sha256((root / "target.py").read_bytes()).hexdigest())
        self.assertTrue(any(item["reason"] == "line-budget" for item in result["dropped"]))
        self.assertEqual(result["reasons"]["target.py"], ["changed-target"])

    def test_scout_re_resolves_same_size_same_mtime_stale_candidates(self):
        root = self.make_root({
            "target.py": "def changed_entry():\n    return 1\n",
            "a_distractor.py": "from target import changed_entry\nchanged_entry()\n",
            "z_relevant.py": "def oldSignal():\n    return None\n",
        })
        get_index(root, refresh=False)
        relevant = root / "z_relevant.py"
        before = relevant.stat()
        relevant.write_text("def newSignal():\n    return None\n", encoding="utf-8")
        os.utime(relevant, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual((relevant.stat().st_size, relevant.stat().st_mtime_ns),
                         (before.st_size, before.st_mtime_ns))

        result = scout_context(root, ["target.py"], symptom="newSignal failed", budget_lines=100)

        self.assertEqual(result["status"], "ok")
        self.assertIn("z_relevant.py", result["re_resolved"])
        self.assertEqual(result["files"][1]["path"], "z_relevant.py")
        self.assertIn("matches-symptom-symbol", result["reasons"]["z_relevant.py"])

    def test_scout_rejects_paths_outside_the_workspace(self):
        root = self.make_root({"target.py": "def changed_entry():\n    return 1\n"})
        with self.assertRaisesRegex(ValueError, "outside workspace"):
            scout_context(root, ["../outside.py"])

    def test_scout_rejects_invalid_line_budget(self):
        root = self.make_root({"target.py": "def changed_entry():\n    return 1\n"})
        for budget in (0, -1, True, 20_001):
            with self.subTest(budget=budget), self.assertRaisesRegex(ValueError, "budget_lines"):
                scout_context(root, ["target.py"], budget_lines=budget)

    def test_missing_or_unmatched_symptom_keeps_graph_ranking(self):
        target, _, _, sources = CASES[0]
        index = self.make_index(sources)
        baseline = rank_related(index, target)
        for symptom in ("", " \t", "definitely_absent_identifier"):
            with self.subTest(symptom=symptom):
                self.assertEqual(rank_related(index, target, symptom=symptom), baseline)

    def test_symptom_finds_definition_and_caller_outside_target_neighborhood(self):
        target = "api/routes.py"
        caller = "workers/consumer.py"
        index = self.make_index({
            target: "def status():\n    return 'healthy'\n",
            "logic/jobs.py": "class RetryQueue:\n    pass\n",
            "logic/policy.py": "class RetryPolicy:\n    pass\n",
            caller: (
                "from logic.jobs import RetryQueue\nfrom logic.policy import RetryPolicy\n"
                "queue, policy = RetryQueue(), RetryPolicy()\n"
            ),
        })
        self.assertEqual(rank_related(index, target), [])

        single = rank_related(index, target, symptom="AttributeError in RetryQueue")
        both = rank_related(index, target, symptom="RetryQueue could not use RetryPolicy")

        self.assertEqual([entry["path"] for entry in single], ["logic/jobs.py", caller])
        self.assertEqual([entry["path"] for entry in both], ["logic/jobs.py", "logic/policy.py", caller])
        self.assertIn("matches-symptom-symbol", single[0]["reasons"])
        self.assertEqual(single[1]["reasons"], ["references-symptom-file"])
        self.assertEqual(both[2], single[1])

    def test_exact_match_outranks_split_identifier_and_ties_sort_by_path(self):
        target = "api/routes.py"
        index = self.make_index({
            target: "def status():\n    return 'healthy'\n",
            "logic/beta.py": "def parseHTTPResponse():\n    pass\n",
            "logic/alpha.py": "def parseHTTPResponse():\n    pass\n",
            "logic/snake.py": "def parse_http_response():\n    pass\n",
            "logic/unrelated.py": "def reparseHTTPResponse():\n    pass\n",
        })

        ranked = rank_related(index, target, symptom="parseHTTPResponse failed")

        self.assertEqual([entry["path"] for entry in ranked], ["logic/alpha.py", "logic/beta.py", "logic/snake.py"])
        self.assertEqual(ranked[0]["score"], ranked[1]["score"])
        self.assertGreater(ranked[1]["score"], ranked[2]["score"])
        self.assertIn("matches-symptom-symbol", ranked[2]["reasons"])

    def test_dependency_context_reuses_symptom_ranking(self):
        target, symptom, relevant, sources = CASES[0]
        index = self.make_index(sources)
        ranked = rank_related(index, target, symptom=symptom)
        context = context_for(index, [target], "dependency", symptom=symptom)

        self.assertEqual(context["files"][:2], [target, relevant])
        self.assertEqual(context["reasons"][relevant], ranked[0]["reasons"])

    def test_context_keeps_multiple_changed_files_unique_with_symptom_ranking(self):
        target, symptom, relevant, sources = CASES[0]
        index = self.make_index(sources)

        context = context_for(index, [target, relevant], "dependency", symptom=symptom)

        self.assertEqual(context["files"], [target, relevant, "audit.py"])
