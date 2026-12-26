"""Disposable deterministic fixtures for implementation-episode plumbing.

These fixtures test the runner, not the product claims of GravitasBench.  Each
task gets an isolated worktree and a task-specific acceptance test; real,
licensed repositories can replace this factory without changing the runner.

Leakage design: the solver worktree receives the broken implementation plus a
trivial import smoke test ONLY. The acceptance test is generated after the
trajectory and runs from a separate private evaluation workspace against a copy
of the allowed candidate file. No hidden test file is written into the solver
worktree. The episode records only its sha256 (`hidden_validator_hash`), never
its content. This protects the artifact boundary in the constrained runner;
it is not an OS sandbox or a guarantee against malicious same-user code.
"""
import hashlib
import json
import shutil
from pathlib import Path


CASES = (
    ("normalize", "def transform(value):\n    return value\n", "self.assertEqual(transform('  Mixed Case  '), 'mixed case')"),
    ("deduplicate", "def transform(value):\n    return value\n", "self.assertEqual(transform(['b', 'a', 'b']), ['a', 'b'])"),
    ("redact", "def transform(value):\n    return value\n", "self.assertEqual(transform({'token': 'secret', 'name': 'Ada'}), {'token': '[redacted]', 'name': 'Ada'})"),
    ("clamp", "def transform(value):\n    return value\n", "self.assertEqual(transform(-3), 0)"),
    ("slug", "def transform(value):\n    return value\n", "self.assertEqual(transform('Hello, World!'), 'hello-world')"),
)

SMOKE_TEST = (
    "import sys\nimport unittest\nfrom pathlib import Path\n\n"
    "sys.path.insert(0, str(Path(__file__).parents[1] / 'src'))\n"
    "import target\n\n"
    "class SmokeTests(unittest.TestCase):\n"
    "    def test_imports(self):\n"
    "        self.assertTrue(callable(target.transform))\n"
)

REGISTRY = Path(__file__).resolve().parents[1] / "tasks-registry.json"


def canary_for_task(task_id):
    """Return the registered task canary without adding it to solver inputs."""
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    record = registry.get("tasks", {}).get(task_id)
    if not isinstance(record, dict) or not isinstance(record.get("canary"), str):
        raise ValueError(f"task {task_id!r} has no registered contamination canary")
    return record["canary"]


def case_for(task_id):
    return CASES[sum(ord(char) for char in task_id) % len(CASES)]


def hidden_test_source(task_id, canary=None):
    """Acceptance test source. Runner-private: never written into the worktree."""
    _, _, assertion = case_for(task_id)
    canary = canary or canary_for_task(task_id)
    return (
        "import sys\nimport unittest\nfrom pathlib import Path\n\n"
        "sys.path.insert(0, str(Path(__file__).parents[1] / 'src'))\n"
        "from target import transform\n\n"
        "class HiddenAcceptanceTests(unittest.TestCase):\n"
        "    def test_expected_behavior(self):\n"
        f"        {assertion}\n\n"
        f"# {canary}\n"
    )


def hidden_test_hash(task_id):
    return hashlib.sha256(hidden_test_source(task_id).encode()).hexdigest()


def materialize(task_id, destination):
    """Create a clean, intentionally failing SOLVER worktree and return metadata.

    The worktree contains the broken implementation and an import smoke test
    only.  Acceptance assertions live exclusively in ``hidden_test_source``.
    """
    destination = Path(destination)
    if destination.exists():
        shutil.rmtree(destination)
    (destination / "src").mkdir(parents=True)
    (destination / "tests").mkdir()
    name, implementation, _ = case_for(task_id)
    (destination / "src" / "target.py").write_text(implementation, encoding="utf-8")
    (destination / "tests" / "test_smoke.py").write_text(SMOKE_TEST, encoding="utf-8")
    return {"fixture_kind": name, "allowed_write_scope": ["src/target.py"],
            "hidden_validator_hash": hidden_test_hash(task_id),
            "validator": "hidden acceptance test (sha256 recorded, content withheld)"}


def find_canary_leaks(destination, canary):
    """List solver-visible fixture files containing a hidden canary marker."""
    root = Path(destination)
    needle = canary.encode("ascii")
    leaked = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            leaked.append(path.relative_to(root).as_posix())
        elif path.is_file() and needle in path.read_bytes():
            leaked.append(path.relative_to(root).as_posix())
    return leaked


def check_holdout(task_id, manifest, include_holdout=False):
    """Refuse holdout tasks unless explicitly included. Returns an error or None."""
    holdout = set((manifest.get("holdout") or {}).get("tasks", []))
    if task_id in holdout and not include_holdout:
        return (f"task {task_id} is in the holdout set "
                f"({sorted(holdout)}); rerun with --include-holdout to use it")
    return None
