"""Bounded, evidence-linked failure recovery for a Gravitas session."""
from __future__ import annotations

import json
import os
import re
import tempfile
from functools import wraps
from pathlib import Path

from evidence_chain import file_lock, verify_chain


MAX_DIAGNOSIS_CYCLES = 2
MAX_PATCH_SAMPLES = 3
FAILURE_ACTIONS = {
    "model_error": "Re-read the failed assertion and make one smaller, targeted change before the next sample.",
    "wrong_context": "Run `gravitas scout` on the failing symbol and changed files, then revise the hypothesis using that ranked context.",
    "wrong_tool": "Check the host tool contract and permissions, then select a supported tool before another sample.",
    "bad_hypothesis": "Form a competing hypothesis with a different declared reproducer or discriminator.",
    "environment": "Repair the environment and rerun the same discriminator without changing source code.",
    "rate_limit": "Wait for the provider limit to clear, then rerun the same discriminator; do not spend extra model credits.",
    "flaky": "Pin the seed and isolate the nondeterministic input before treating a passing run as evidence.",
    "regression": "Inspect the full diff and run impact validators over the changed dependency surface.",
    "incomplete_requirements": "Re-read the task contract and map the missing behavior to an acceptance criterion.",
}
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_HASH = re.compile(r"^[a-f0-9]{64}$")
_TOP_KEYS = {"version", "diagnosis_cycles", "patch_samples", "hypotheses"}
_HYPOTHESIS_KEYS = {
    "id", "claim", "discriminator", "criterion_id", "reproducer_id",
    "failure_class", "baseline", "samples",
}
_SAMPLE_KEYS = {"id", "status", "event_hash", "failure_class", "next_action"}


def _serialized(function):
    @wraps(function)
    def run(session_dir, *args, **kwargs):
        session = _session_dir(session_dir)
        with file_lock(session / ".recovery.lock", timeout=10):
            return function(session, *args, **kwargs)
    return run


def _session_dir(session_dir: str | Path) -> Path:
    path = Path(session_dir)
    if not path.is_dir() or path.is_symlink():
        raise ValueError(f"not a safe session directory: {path}")
    if not (path / "contract.json").is_file():
        raise ValueError("session has no contract.json")
    return path


def _empty_state() -> dict:
    return {"version": 1, "diagnosis_cycles": 0, "patch_samples": 0, "hypotheses": []}


def load_state(session_dir: str | Path) -> dict:
    session = _session_dir(session_dir)
    path = session / "hypotheses.json"
    if path.is_symlink():
        raise ValueError("hypotheses.json must not be a symlink")
    if not path.exists():
        return _empty_state()
    if path.stat().st_size > 1_000_000:
        raise ValueError("hypotheses.json exceeds the 1 MB state limit")
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"hypotheses.json is unreadable: {error}") from error
    if (not isinstance(state, dict) or set(state) != _TOP_KEYS
            or type(state.get("version")) is not int or state.get("version") != 1
            or type(state.get("diagnosis_cycles")) is not int
            or type(state.get("patch_samples")) is not int
            or not isinstance(state.get("hypotheses"), list)):
        raise ValueError("hypotheses.json has an invalid state shape")
    hypotheses = state["hypotheses"]
    if (len(hypotheses) > MAX_DIAGNOSIS_CYCLES
            or state["diagnosis_cycles"] != len(hypotheses)):
        raise ValueError("hypotheses.json exceeds the diagnosis-cycle limit")
    sample_count = 0
    identifiers = set()
    for hypothesis in hypotheses:
        if not isinstance(hypothesis, dict) or set(hypothesis) != _HYPOTHESIS_KEYS:
            raise ValueError("hypotheses.json contains an invalid hypothesis")
        if (not isinstance(hypothesis.get("id"), str) or not _ID.fullmatch(hypothesis["id"])
                or hypothesis["id"] in identifiers
                or not all(isinstance(hypothesis.get(key), str) and hypothesis[key]
                           for key in ("claim", "discriminator", "criterion_id", "reproducer_id", "failure_class"))
                or hypothesis["failure_class"] not in FAILURE_ACTIONS
                or not isinstance(hypothesis.get("samples"), list)):
            raise ValueError("hypotheses.json contains invalid hypothesis fields")
        identifiers.add(hypothesis["id"])
        baseline = hypothesis.get("baseline")
        if baseline is not None and (
            not isinstance(baseline, dict)
            or set(baseline) != {"event_hash", "verdict"}
            or not isinstance(baseline.get("event_hash"), str)
            or not _HASH.fullmatch(baseline["event_hash"])
            or baseline.get("verdict") not in ("FAIL", "PASS")
        ):
            raise ValueError("hypotheses.json contains invalid baseline evidence")
        for sample in hypothesis["samples"]:
            if (not isinstance(sample, dict) or set(sample) != _SAMPLE_KEYS
                    or not isinstance(sample.get("id"), str) or not _ID.fullmatch(sample["id"])
                    or sample["id"] in identifiers
                    or sample.get("status") not in ("pending", "FAIL", "PASS")):
                raise ValueError("hypotheses.json contains an invalid patch sample")
            identifiers.add(sample["id"])
            sample_count += 1
            event_hash = sample.get("event_hash")
            if sample["status"] == "pending":
                if event_hash is not None or sample.get("failure_class") is not None or sample.get("next_action") is not None:
                    raise ValueError("pending patch sample contains an outcome")
            else:
                if not isinstance(event_hash, str) or not _HASH.fullmatch(event_hash):
                    raise ValueError("patch sample outcome is invalid")
                if sample["status"] == "PASS":
                    if (sample.get("failure_class") is not None
                            or sample.get("next_action") != "Run the required owned validators, then verify the session."):
                        raise ValueError("passing patch sample outcome is invalid")
                else:
                    category = sample.get("failure_class")
                    expected_action = ("Classify this failed sample with `gravitas recovery classify`."
                                       if category is None else
                                       FAILURE_ACTIONS.get(category) if isinstance(category, str) else None)
                    if not expected_action or sample.get("next_action") != expected_action:
                        raise ValueError("failed patch sample has no valid classification and next action")
    if sample_count != state["patch_samples"] or sample_count > MAX_PATCH_SAMPLES:
        raise ValueError("hypotheses.json exceeds the patch-sample limit")
    _validate_linked_events(session, state)
    return state


def _validate_linked_events(session: Path, state: dict) -> None:
    expected = {}
    for hypothesis in state["hypotheses"]:
        baseline = hypothesis["baseline"]
        if baseline:
            expected[baseline["event_hash"]] = (hypothesis, None, "before", baseline["verdict"])
        for sample in hypothesis["samples"]:
            if sample["event_hash"]:
                expected[sample["event_hash"]] = (hypothesis, sample, "after", sample["status"])
    if not expected:
        return
    ledger = session / "evidence.jsonl"
    valid, reason = verify_chain(ledger)
    if not valid:
        raise ValueError(f"recovery evidence ledger is invalid: {reason}")
    found = {}
    try:
        for line in ledger.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            if isinstance(entry, dict) and isinstance(entry.get("event_hash"), str):
                found[entry["event_hash"]] = entry
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"recovery evidence ledger is unreadable: {error}") from error
    for event_hash, (hypothesis, sample, phase, verdict) in expected.items():
        entry = found.get(event_hash)
        criterion_ids = entry.get("criterion_ids") if isinstance(entry, dict) else None
        if (not isinstance(entry, dict) or not isinstance(criterion_ids, list)
                or entry.get("source") != "reproducer"
                or entry.get("hypothesis_id") != hypothesis["id"]
                or entry.get("reproducer_id") != hypothesis["reproducer_id"]
                or hypothesis["criterion_id"] not in criterion_ids
                or entry.get("phase") != phase or entry.get("verdict") != verdict
                or (sample is not None and entry.get("recovery_sample_id") != sample["id"])):
            raise ValueError("hypotheses.json contains evidence not linked to its declared reproducer run")


def _save(session: Path, state: dict) -> None:
    state["diagnosis_cycles"] = len(state["hypotheses"])
    state["patch_samples"] = sum(len(item["samples"]) for item in state["hypotheses"])
    target = session / "hypotheses.json"
    if target.is_symlink():
        raise ValueError("hypotheses.json must not be a symlink")
    fd, temporary = tempfile.mkstemp(prefix=".hypotheses-", dir=session)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(state, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _contract_pair(session: Path, criterion_id: str, reproducer_id: str) -> None:
    try:
        contract = json.loads((session / "contract.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"session contract is unreadable: {error}") from error
    if not isinstance(contract, dict):
        raise ValueError("session contract must contain an object")
    raw_criteria = contract.get("acceptance_criteria")
    if not isinstance(raw_criteria, list):
        raise ValueError("session contract must declare its acceptance criteria")
    criteria = {item.get("id") for item in raw_criteria
                if isinstance(item, dict) and isinstance(item.get("id"), str)}
    if criterion_id not in criteria:
        raise ValueError(f"criterion {criterion_id!r} is not declared by the session contract")
    reproducers = contract.get("reproducers", [])
    definition = next((item for item in reproducers if isinstance(item, dict)
                       and item.get("id") == reproducer_id), None) if isinstance(reproducers, list) else None
    linked_criteria = definition.get("criterion_ids") if definition else None
    if (definition is None or not isinstance(definition.get("command"), list)
            or not definition["command"] or any(not isinstance(part, str) for part in definition["command"])
            or not isinstance(linked_criteria, list)
            or any(not isinstance(value, str) for value in linked_criteria)
            or criterion_id not in linked_criteria):
        raise ValueError("hypothesis needs a contract-declared reproducer linked to its criterion")


@_serialized
def add_hypothesis(session_dir: str | Path, *, hypothesis_id: str, claim: str,
                   discriminator: str, criterion_id: str, reproducer_id: str,
                   failure_class: str) -> dict:
    session = _session_dir(session_dir)
    state = load_state(session)
    if not isinstance(hypothesis_id, str) or not _ID.fullmatch(hypothesis_id):
        raise ValueError("hypothesis ID must use letters, digits, dot, underscore, or hyphen")
    if not isinstance(failure_class, str) or failure_class not in FAILURE_ACTIONS:
        raise ValueError(f"failure class must be one of: {', '.join(FAILURE_ACTIONS)}")
    if not all(isinstance(value, str) and value for value in (criterion_id, reproducer_id)):
        raise ValueError("criterion and reproducer IDs must be non-empty strings")
    for name, value in (("claim", claim), ("discriminator", discriminator)):
        if not isinstance(value, str) or not value.strip() or len(value) > 500:
            raise ValueError(f"{name} must contain 1-500 characters")
    if len(state["hypotheses"]) >= MAX_DIAGNOSIS_CYCLES:
        raise ValueError("diagnosis-cycle limit reached; stop and report the unresolved failure")
    if any(item["id"] == hypothesis_id for item in state["hypotheses"]):
        raise ValueError(f"hypothesis {hypothesis_id!r} already exists")
    discriminator_key = discriminator.strip().casefold()
    if any(item["reproducer_id"] == reproducer_id
           and item["discriminator"].strip().casefold() == discriminator_key
           for item in state["hypotheses"]):
        raise ValueError("competing hypothesis must change its discriminator or declared reproducer")
    if any(sample["status"] == "PASS" for item in state["hypotheses"] for sample in item["samples"]):
        raise ValueError("a passing patch sample already confirmed the reproducer; run required validators")
    for item in state["hypotheses"]:
        if item["baseline"] is None:
            raise ValueError("record the previous hypothesis's baseline before starting another cycle")
        if any(sample["status"] == "pending" for sample in item["samples"]):
            raise ValueError("finish the pending patch sample before starting another cycle")
        if any(sample["status"] == "FAIL" and sample["failure_class"] is None for sample in item["samples"]):
            raise ValueError("classify every failed sample before starting another cycle")
    _contract_pair(session, criterion_id, reproducer_id)
    item = {"id": hypothesis_id, "claim": claim.strip(), "discriminator": discriminator.strip(),
            "criterion_id": criterion_id, "reproducer_id": reproducer_id,
            "failure_class": failure_class, "baseline": None, "samples": []}
    state["hypotheses"].append(item)
    _save(session, state)
    return {"ok": True, "hypothesis_id": hypothesis_id,
            "next_action": f"Run the declared failing reproducer with `gravitas repro --phase before --hypothesis-id {hypothesis_id}`."}


@_serialized
def add_sample(session_dir: str | Path, hypothesis_id: str) -> dict:
    session = _session_dir(session_dir)
    state = load_state(session)
    item = next((hyp for hyp in state["hypotheses"] if hyp["id"] == hypothesis_id), None)
    if item is None:
        raise ValueError(f"unknown hypothesis {hypothesis_id!r}")
    if item["baseline"] is None or item["baseline"]["verdict"] != "FAIL":
        raise ValueError("a patch sample requires hash-linked failing baseline evidence")
    if any(sample["status"] == "pending" for sample in item["samples"]):
        raise ValueError("finish the pending patch sample before starting another")
    if any(sample["status"] == "FAIL" and sample["failure_class"] is None for sample in item["samples"]):
        raise ValueError("classify the prior failed sample before starting another")
    if (item["samples"] and item["samples"][-1]["failure_class"] == "bad_hypothesis"):
        raise ValueError("the failed hypothesis requires a new diagnosis cycle, not another sample")
    if not item["samples"] and item["failure_class"] == "bad_hypothesis":
        raise ValueError("the initial diagnosis requires a competing hypothesis, not a patch sample")
    if any(sample["status"] == "PASS" for sample in item["samples"]):
        raise ValueError("a passing sample already confirmed the reproducer; run required validators")
    if state["patch_samples"] >= MAX_PATCH_SAMPLES:
        raise ValueError("patch-sample limit reached; stop and report the unresolved failure")
    cause_action = (item["samples"][-1]["next_action"] if item["samples"]
                    else FAILURE_ACTIONS[item["failure_class"]])
    sample_id = f"P{state['patch_samples'] + 1}"
    sample = {"id": sample_id, "status": "pending", "event_hash": None,
              "failure_class": None, "next_action": None}
    item["samples"].append(sample)
    _save(session, state)
    return {"ok": True, "hypothesis_id": hypothesis_id, "sample_id": sample_id,
            "next_action": (f"{cause_action} Then apply one changed, scoped patch and run the same declared reproducer "
                            f"with `--sample-id {sample_id} --phase after`.")}


@_serialized
def classify_sample(session_dir: str | Path, hypothesis_id: str,
                    sample_id: str, failure_class: str) -> dict:
    session = _session_dir(session_dir)
    state = load_state(session)
    if not isinstance(failure_class, str) or failure_class not in FAILURE_ACTIONS:
        raise ValueError(f"failure class must be one of: {', '.join(FAILURE_ACTIONS)}")
    item = next((hyp for hyp in state["hypotheses"] if hyp["id"] == hypothesis_id), None)
    sample = next((sample for sample in item["samples"] if sample["id"] == sample_id), None) if item else None
    if sample is None or sample["status"] != "FAIL" or sample["failure_class"] is not None:
        raise ValueError("classification requires one unclassified failed patch sample")
    sample["failure_class"] = failure_class
    sample["next_action"] = FAILURE_ACTIONS[failure_class]
    _save(session, state)
    return {"ok": True, "hypothesis_id": hypothesis_id, "sample_id": sample_id,
            "failure_class": failure_class, "next_action": sample["next_action"]}


@_serialized
def prepare_reproducer(session_dir: str | Path, *, hypothesis_id: str,
                       sample_id: str | None, phase: str,
                       criterion_id: str, reproducer_id: str) -> dict:
    session = _session_dir(session_dir)
    state = load_state(session)
    item = next((hyp for hyp in state["hypotheses"] if hyp["id"] == hypothesis_id), None)
    if item is None:
        raise ValueError(f"unknown hypothesis {hypothesis_id!r}")
    if (item["criterion_id"] != criterion_id or item["reproducer_id"] != reproducer_id):
        raise ValueError("reproducer does not match the hypothesis's declared criterion and discriminator")
    if phase == "before":
        if sample_id is not None or item["baseline"] is not None:
            raise ValueError("each hypothesis permits one baseline reproducer run")
    else:
        sample = next((row for row in item["samples"] if row["id"] == sample_id), None)
        if sample is None or sample["status"] != "pending":
            raise ValueError("after reproduction requires a pending patch sample from `gravitas recovery sample`")
        if item["baseline"] is None or item["baseline"]["verdict"] != "FAIL":
            raise ValueError("after reproduction requires a linked failing baseline")
    return item


@_serialized
def record_reproducer(session_dir: str | Path, entry: dict) -> dict:
    session = _session_dir(session_dir)
    state = load_state(session)
    if not isinstance(entry, dict):
        raise ValueError("reproducer evidence must be an object")
    hypothesis_id = entry.get("hypothesis_id")
    item = next((hyp for hyp in state["hypotheses"] if hyp["id"] == hypothesis_id), None)
    event_hash = entry.get("event_hash")
    verdict = entry.get("verdict")
    if (item is None or entry.get("source") != "reproducer"
            or verdict not in ("PASS", "FAIL")
            or not isinstance(event_hash, str) or not _HASH.fullmatch(event_hash)):
        raise ValueError("reproducer evidence cannot be linked to the recovery state")
    criterion_ids = entry.get("criterion_ids")
    if (not isinstance(criterion_ids, list) or entry.get("phase") not in ("before", "after")
            or entry.get("reproducer_id") != item["reproducer_id"]
            or item["criterion_id"] not in criterion_ids):
        raise ValueError("reproducer evidence does not match the hypothesis contract")
    if entry.get("phase") == "before":
        if item["baseline"] is not None:
            raise ValueError("baseline evidence was already recorded for this hypothesis")
        item["baseline"] = {"event_hash": event_hash, "verdict": verdict}
        if verdict == "FAIL" and item["failure_class"] == "bad_hypothesis":
            next_action = "Register a competing hypothesis with a different discriminator or declared reproducer."
        elif verdict == "FAIL":
            next_action = "Start one bounded patch sample."
        else:
            next_action = "The discriminator did not reproduce the reported failure; revise the hypothesis or stop."
    else:
        sample_id = entry.get("recovery_sample_id")
        sample = next((row for row in item["samples"] if row["id"] == sample_id), None)
        if sample is None or sample["status"] != "pending":
            raise ValueError("patch sample is missing or already has an outcome")
        sample["status"] = verdict
        sample["event_hash"] = event_hash
        sample["next_action"] = (
            "Run the required owned validators, then verify the session."
            if verdict == "PASS" else "Classify this failed sample with `gravitas recovery classify`."
        )
        next_action = sample["next_action"]
    _save(session, state)
    return {"ok": True, "hypothesis_id": hypothesis_id, "verdict": verdict,
            "event_hash": event_hash, "next_action": next_action}


@_serialized
def status(session_dir: str | Path) -> dict:
    state = load_state(session_dir)
    cycles, samples = state["diagnosis_cycles"], state["patch_samples"]
    hypotheses = state["hypotheses"]
    if any(sample["status"] == "PASS" for item in hypotheses for sample in item["samples"]):
        phase, action = "confirmed", "Run the required owned validators, then verify the session."
    elif not hypotheses:
        phase, action = "ready", "Register the first concrete hypothesis and its declared discriminator."
    else:
        item = hypotheses[-1]
        if item["baseline"] is None:
            phase, action = "baseline", f"Run the declared failing reproducer with `--phase before --hypothesis-id {item['id']}`."
        elif item["baseline"]["verdict"] != "FAIL":
            phase = "replan" if cycles < MAX_DIAGNOSIS_CYCLES else "stopped"
            action = ("Register a second hypothesis with a different discriminator or declared reproducer."
                      if cycles < MAX_DIAGNOSIS_CYCLES else
                      "Stop: the diagnosis-cycle cap is reached and the failure is unresolved.")
        elif item["samples"] and item["samples"][-1]["status"] == "pending":
            phase, action = "verify_sample", f"Run the same reproducer with `--phase after --sample-id {item['samples'][-1]['id']}`."
        elif item["samples"] and item["samples"][-1]["status"] == "FAIL" and item["samples"][-1]["failure_class"] is None:
            phase, action = "classify", f"Classify failed sample {item['samples'][-1]['id']} to record its next action."
        elif samples >= MAX_PATCH_SAMPLES:
            phase, action = "stopped", "Stop: the patch-sample cap is reached and no discriminator passed."
        elif item["samples"] and item["samples"][-1]["status"] == "FAIL" and item["samples"][-1]["failure_class"] == "bad_hypothesis":
            phase = "replan" if cycles < MAX_DIAGNOSIS_CYCLES else "stopped"
            action = ("Register a competing hypothesis with a different discriminator or declared reproducer."
                      if cycles < MAX_DIAGNOSIS_CYCLES else
                      "Stop: the diagnosis-cycle cap is reached and the failure is unresolved.")
        elif item["samples"] and item["samples"][-1]["status"] == "FAIL":
            phase, action = "replan", (item["samples"][-1]["next_action"]
                                         + " Then register another changed patch sample.")
        elif not item["samples"] and item["failure_class"] == "bad_hypothesis":
            phase = "replan" if cycles < MAX_DIAGNOSIS_CYCLES else "stopped"
            action = ("Register a competing hypothesis with a different discriminator or declared reproducer."
                      if cycles < MAX_DIAGNOSIS_CYCLES else
                      "Stop: the diagnosis-cycle cap is reached and the failure is unresolved.")
        else:
            cause_action = item["samples"][-1]["next_action"] if item["samples"] else FAILURE_ACTIONS[item["failure_class"]]
            phase, action = "patch", (cause_action
                                       + " Then register one patch sample, make one changed attempt, and run the linked after reproducer.")
    return {"ok": True, "phase": phase, "diagnosis_cycles": cycles,
            "patch_samples": samples,
            "limits": {"diagnosis_cycles": MAX_DIAGNOSIS_CYCLES, "patch_samples": MAX_PATCH_SAMPLES},
            "next_action": action, "hypotheses": hypotheses}
