#!/usr/bin/env python3
"""Deterministic auto-swarm & autonomous model/effort planner for Gravitas.

Builds on :func:`gravitas_policy.decide` without altering its published schema.
Two responsibilities:

1. **Auto-swarm initiation** (:func:`plan_swarm`): deterministically decide
   whether a task warrants spawning a ``/swarm`` based on complexity, risk,
   planning depth, parallelism, file fanout, acceptance criteria count, and
   expected execution length. Trivial or localized tasks stay single-agent.
2. **Autonomous model & effort selection** (:func:`select_role_profile`):
   choose a model-agnostic tier (``fast`` | ``balanced`` | ``frontier``) and
   reasoning effort (``low`` | ``medium`` | ``high``) for the coordinator and
   each swarm worker role (``explorer``, ``architect``, ``implementer``,
   ``verifier``), adjusting cleanly for budget profile and low-quota fallback.
"""
from __future__ import annotations

from gravitas_policy import READ_ONLY_MODES, _safe_int, decide, normalize_mode

MODEL_TIERS = ("fast", "balanced", "frontier")
EFFORT_LEVELS = ("low", "medium", "high")
SWARM_ROLES = ("explorer", "architect", "implementer", "verifier")
BUDGET_PROFILES = ("eco", "balanced", "deep", "team")

ROLE_ALIASES = {
    "researcher": "explorer",
    "investigator": "explorer",
    "coder": "implementer",
    "builder": "implementer",
    "author": "implementer",
    "reviewer": "verifier",
    "auditor": "verifier",
    "test-adversary": "verifier",
    "planner": "architect",
}

MODEL_TIER_GUIDANCE = {
    "fast": "Fast/lite tier (low latency, low quota cost) for read-only lookups, recon, docs, and formatting.",
    "balanced": "Balanced coding tier for scoped implementation, multi-file refactors, and standard verification.",
    "frontier": "Pro/frontier reasoning tier for architecture, security/migrations, subtle debugging, and adversarial verification.",
}

_TIER_INDEX = {tier: idx for idx, tier in enumerate(MODEL_TIERS)}
_EFFORT_INDEX = {level: idx for idx, level in enumerate(EFFORT_LEVELS)}


def _normalize_budget(value: object) -> str:
    if isinstance(value, str):
        candidate = value.strip().lower()
        if candidate in BUDGET_PROFILES:
            return candidate
    return "balanced"


def _normalize_role(role: object) -> str:
    if not isinstance(role, str) or not role.strip():
        raise ValueError("role must be a non-empty string")
    key = role.strip().lower()
    key = ROLE_ALIASES.get(key, key)
    if key not in SWARM_ROLES and key != "coordinator":
        raise ValueError(f"unknown swarm role {role!r}; expected one of {(*SWARM_ROLES, 'coordinator')}")
    return key


def _shift_tier(tier: str, delta: int) -> str:
    idx = max(0, min(len(MODEL_TIERS) - 1, _TIER_INDEX[tier] + delta))
    return MODEL_TIERS[idx]


def _shift_effort(effort: str, delta: int) -> str:
    idx = max(0, min(len(EFFORT_LEVELS) - 1, _EFFORT_INDEX[effort] + delta))
    return EFFORT_LEVELS[idx]


def _extract_metrics(signals: dict) -> dict:
    uncertainty = signals.get("uncertainty", "low")
    if uncertainty not in ("low", "medium", "high"):
        uncertainty = "low"
    files = max(1, _safe_int(signals.get("files", 1), default=1))
    criteria_count = max(0, _safe_int(signals.get("criteria_count", 0), default=0))
    independent_workstreams = max(1, _safe_int(signals.get("independent_workstreams", 1), default=1))
    repeated_failures = max(0, _safe_int(signals.get("repeated_failures", 0), default=0))
    estimated_steps = max(0, _safe_int(signals.get("estimated_steps", 0), default=0))
    estimated_minutes = max(0, _safe_int(signals.get("estimated_minutes", 0), default=0))
    high_stakes = bool(
        signals.get("destructive")
        or signals.get("security")
        or signals.get("auth")
        or signals.get("migration")
        or signals.get("broad_fanout")
    )
    lengthy = bool(signals.get("lengthy") or estimated_steps >= 15 or estimated_minutes >= 15)
    return {
        "uncertainty": uncertainty,
        "files": files,
        "criteria_count": criteria_count,
        "independent_workstreams": independent_workstreams,
        "repeated_failures": repeated_failures,
        "estimated_steps": estimated_steps,
        "estimated_minutes": estimated_minutes,
        "high_stakes": high_stakes,
        "broad_fanout": bool(signals.get("broad_fanout")),
        "lengthy": lengthy,
        "read_only": bool(signals.get("read_only")),
        "trivial": bool(signals.get("trivial")),
        "strict": bool(signals.get("strict")),
        "architecture": bool(signals.get("architecture")),
        "multi_stage": bool(signals.get("multi_stage")),
        "dependent_files": bool(signals.get("dependent_files")),
        "shared_module": bool(signals.get("shared_module")),
        "localization_uncertain": bool(signals.get("localization_uncertain")),
        "scope_expanded": bool(signals.get("scope_expanded")),
    }


def select_role_profile(
    role: str,
    signals: dict,
    *,
    decision: dict | None = None,
    budget_profile: str = "balanced",
    quota_low: bool = False,
) -> dict:
    """Select deterministic model tier and reasoning effort for one swarm role."""
    canonical_role = _normalize_role(role)
    if not isinstance(signals, dict):
        signals = {}
    decision = decision if isinstance(decision, dict) else decide(signals)
    budget = _normalize_budget(budget_profile)
    m = _extract_metrics(signals)
    planning = decision.get("planning", "direct")
    verification_depth = decision.get("verification_depth", "targeted")
    reasons: list[str] = []

    if canonical_role == "explorer":
        tier, effort = "fast", "low"
        reasons.append("explorer-fast-default")
        if m["uncertainty"] == "high" or m["localization_uncertain"] or m["broad_fanout"]:
            effort = "medium"
            reasons.append("elevated-discovery-uncertainty")
        if m["uncertainty"] == "high" and m["broad_fanout"]:
            tier = "balanced"
            reasons.append("broad-high-uncertainty-recon")

    elif canonical_role == "architect":
        tier, effort = "frontier", "high"
        reasons.append("architect-frontier-default")
        if not m["high_stakes"] and not m["architecture"] and planning != "deep" and m["uncertainty"] == "low":
            tier, effort = "balanced", "medium"
            reasons = ["architect-bounded-scope"]

    elif canonical_role == "implementer":
        if m["trivial"] and not m["high_stakes"] and planning == "direct":
            tier, effort = "fast", "low"
            reasons.append("trivial-localized-edit")
        else:
            tier, effort = "balanced", "medium"
            reasons.append("implementer-balanced-default")
            if (
                m["high_stakes"]
                or planning in ("deep", "replan")
                or m["repeated_failures"] >= 2
                or m["strict"]
            ):
                effort = "high"
                reasons.append("high-risk-or-replan-effort")
            if (
                signals.get("security")
                or signals.get("auth")
                or signals.get("migration")
                or signals.get("destructive")
                or m["architecture"]
                or (m["repeated_failures"] >= 2 and m["uncertainty"] == "high")
            ):
                tier = "frontier"
                reasons.append("critical-domain-frontier-tier")

    elif canonical_role == "verifier":
        tier, effort = "balanced", "medium"
        reasons.append("verifier-balanced-default")
        if m["files"] >= 4 or m["criteria_count"] >= 3 or m["shared_module"]:
            effort = "high"
            reasons.append("broad-verification-surface")
        if (
            m["high_stakes"]
            or m["strict"]
            or verification_depth == "full"
            or planning in ("deep", "replan")
        ):
            tier, effort = "frontier", "high"
            reasons.append("high-stakes-independent-verification")

    else:  # coordinator
        if (m["trivial"] or planning == "direct") and not m["high_stakes"] and not m["lengthy"] and m["independent_workstreams"] <= 1:
            tier, effort = "fast", "low"
            reasons.append("coordinator-direct-fast")
        elif planning in ("deep", "replan") or m["high_stakes"] or m["architecture"]:
            tier, effort = "frontier", "high"
            reasons.append("coordinator-complex-frontier")
        else:
            tier, effort = "balanced", "medium"
            reasons.append("coordinator-balanced-default")

    # Budget profile calibration.
    if budget == "eco":
        if tier == "frontier" and not (canonical_role in ("architect", "verifier") and (m["strict"] or signals.get("security"))):
            tier = _shift_tier(tier, -1)
            reasons.append("eco-budget-tier-cap")
        if effort == "high" and not m["high_stakes"]:
            effort = _shift_effort(effort, -1)
            reasons.append("eco-budget-effort-cap")
    elif budget == "deep" and planning != "direct":
        if canonical_role in ("architect", "verifier"):
            tier, effort = "frontier", "high"
            reasons.append("deep-budget-elevation")
        elif canonical_role == "implementer" and effort == "low":
            effort = "medium"
            reasons.append("deep-budget-floor")

    # Quota-aware graceful degradation (preserve effort where risk is high).
    if quota_low:
        if tier == "frontier":
            tier = "balanced"
            reasons.append("quota-low-step-down")
        elif tier == "balanced" and canonical_role == "explorer":
            tier = "fast"
            reasons.append("quota-low-step-down")

    return {
        "role": canonical_role,
        "model_tier": tier,
        "effort": effort,
        "reason_codes": sorted(set(reasons)),
    }


def plan_swarm(
    signals: dict,
    *,
    decision: dict | None = None,
    budget_profile: str | None = None,
    quota_low: bool | None = None,
) -> dict:
    """Produce a deterministic auto-swarm & model/effort plan from task signals."""
    if not isinstance(signals, dict):
        signals = {}
    decision = decision if isinstance(decision, dict) else decide(signals)
    budget = _normalize_budget(
        budget_profile if budget_profile is not None else signals.get("budget_profile", signals.get("budget", "balanced"))
    )
    low_quota = bool(quota_low if quota_low is not None else signals.get("quota_low", False))
    m = _extract_metrics(signals)
    planning = decision.get("planning", "direct")

    trigger_reasons: list[str] = []
    if planning == "deep":
        trigger_reasons.append("deep-planning-required")
    if m["independent_workstreams"] >= 2:
        trigger_reasons.append("multiple-independent-workstreams")
    if m["files"] >= 4 or (m["files"] >= 3 and (m["dependent_files"] or m["shared_module"])):
        trigger_reasons.append("multi-file-complexity")
    if m["criteria_count"] >= 3:
        trigger_reasons.append("multiple-acceptance-criteria")
    if m["lengthy"]:
        trigger_reasons.append("lengthy-execution")
    if m["multi_stage"]:
        trigger_reasons.append("multi-stage-workflow")
    if m["architecture"]:
        trigger_reasons.append("architectural-scope")
    if planning == "replan" and (m["repeated_failures"] >= 2 or m["scope_expanded"]):
        trigger_reasons.append("replan-escalation")
    if budget == "team" and (m["files"] >= 2 or m["criteria_count"] >= 2 or planning != "direct"):
        trigger_reasons.append("team-budget-profile")

    simple_override = (
        (m["trivial"] or m["read_only"])
        and not m["high_stakes"]
        and not m["lengthy"]
        and not m["multi_stage"]
        and not m["architecture"]
        and m["independent_workstreams"] <= 1
        and m["files"] < 4
        and m["criteria_count"] < 3
    )

    if simple_override or not trigger_reasons:
        should_swarm = False
        swarm_reasons = ["single-agent-sufficient"]
    elif budget == "eco" and not (
        m["high_stakes"] or m["independent_workstreams"] >= 3 or m["lengthy"] or m["architecture"]
    ):
        should_swarm = False
        swarm_reasons = ["eco-budget-single-agent"]
    else:
        should_swarm = True
        swarm_reasons = sorted(set(trigger_reasons))

    if low_quota:
        swarm_reasons = sorted(set(swarm_reasons) | {"quota-low-fallback"})

    coordinator = select_role_profile(
        "coordinator", signals, decision=decision, budget_profile=budget, quota_low=low_quota
    )
    role_profiles = {
        role: select_role_profile(
            role, signals, decision=decision, budget_profile=budget, quota_low=low_quota
        )
        for role in SWARM_ROLES
    }

    roster: list[dict] = []
    if should_swarm:
        need_explorer = (
            m["localization_uncertain"]
            or m["uncertainty"] in ("medium", "high")
            or m["broad_fanout"]
            or m["files"] >= 4
            or m["multi_stage"]
            or m["lengthy"]
            or m["read_only"]
        )
        need_architect = (
            planning in ("deep", "replan")
            or m["architecture"]
            or bool(signals.get("migration") or signals.get("security") or signals.get("auth"))
            or m["broad_fanout"]
            or m["uncertainty"] == "high"
            or m["independent_workstreams"] >= 3
        )
        if need_explorer:
            profile = role_profiles["explorer"]
            roster.append({
                "role": "explorer",
                "count": 1,
                "model_tier": profile["model_tier"],
                "effort": profile["effort"],
                "workspace": "inherit",
            })
        if need_architect:
            profile = role_profiles["architect"]
            roster.append({
                "role": "architect",
                "count": 1,
                "model_tier": profile["model_tier"],
                "effort": profile["effort"],
                "workspace": "inherit",
            })
        if not m["read_only"]:
            max_workers = 4 if budget == "team" else 3
            impl_count = min(max_workers, m["independent_workstreams"]) if m["independent_workstreams"] >= 2 else 1
            profile = role_profiles["implementer"]
            roster.append({
                "role": "implementer",
                "count": impl_count,
                "model_tier": profile["model_tier"],
                "effort": profile["effort"],
                "workspace": "share" if impl_count > 1 else "inherit",
            })
        verifier_profile = role_profiles["verifier"]
        roster.append({
            "role": "verifier",
            "count": 1,
            "model_tier": verifier_profile["model_tier"],
            "effort": verifier_profile["effort"],
            "workspace": "inherit",
        })

    return {
        "should_swarm": should_swarm,
        "mode": "swarm" if should_swarm else "single-agent",
        "recommended_command": "/swarm" if should_swarm else None,
        "budget_profile": budget,
        "quota_low": low_quota,
        "decision": decision,
        "reason_codes": swarm_reasons,
        "coordinator": coordinator,
        "role_profiles": role_profiles,
        "recommended_roster": roster,
        "model_tier_guidance": dict(MODEL_TIER_GUIDANCE),
        "fallback_policy": {
            "inspect_models_action": 'swarm{action:"models"}',
            "switch_model_action": 'swarm{action:"model"}',
            "preserve_conversation_on_quota_switch": True,
        },
    }


def plan_swarm_for_contract(
    contract: dict,
    signals: dict | None = None,
    *,
    budget_profile: str | None = None,
    quota_low: bool | None = None,
) -> dict:
    """Derive task signals from a Gravitas task contract and compute its swarm plan."""
    if not isinstance(contract, dict):
        contract = {}
    merged = dict(signals) if isinstance(signals, dict) else {}

    mode = normalize_mode(contract.get("mode", "implement"))
    if mode in READ_ONLY_MODES and "read_only" not in merged:
        merged["read_only"] = True
    if mode == "migration" and "migration" not in merged:
        merged["migration"] = True
    if mode == "security-review" and "security" not in merged:
        merged["security"] = True

    criteria = contract.get("acceptance_criteria")
    if isinstance(criteria, list) and "criteria_count" not in merged:
        merged["criteria_count"] = len(criteria)

    scope = contract.get("allowed_write_scope")
    if isinstance(scope, list) and "files" not in merged and len(scope) > 1:
        merged["files"] = len(scope)

    policy = contract.get("policy")
    if isinstance(policy, dict):
        if "uncertainty" not in merged and policy.get("uncertainty") in ("low", "medium", "high"):
            merged["uncertainty"] = policy["uncertainty"]
        if policy.get("action_risk") == "destructive" and "destructive" not in merged:
            merged["destructive"] = True
        if policy.get("blast_radius") in ("subsystem", "platform") and "broad_fanout" not in merged:
            merged["broad_fanout"] = True

    risk_level = str(contract.get("risk_level", contract.get("risk", ""))).strip().lower()
    if risk_level in ("high", "critical") and "uncertainty" not in merged:
        merged["uncertainty"] = "high"

    effective_budget = (
        budget_profile
        if budget_profile is not None
        else contract.get("budget_profile", contract.get("budget", merged.get("budget_profile", "balanced")))
    )
    return plan_swarm(merged, budget_profile=effective_budget, quota_low=quota_low)


__all__ = [
    "MODEL_TIERS",
    "EFFORT_LEVELS",
    "SWARM_ROLES",
    "BUDGET_PROFILES",
    "ROLE_ALIASES",
    "MODEL_TIER_GUIDANCE",
    "select_role_profile",
    "plan_swarm",
    "plan_swarm_for_contract",
]
