"""S8 helpers for the web UI: providers through ui_bridge, variants, permission views, comparison.

``ui_bridge`` (contract C5) is written by the AI side. It is imported lazily and the
UI keeps working without it: scripted agents always run, and the real-model path
falls back to the Gemini runner in ``live.py``. API keys are never read here; the
UI only shows ``available`` and ``reason``.
"""

import importlib
import os

from handofflock.experiments import runner
from handofflock.experiments.ablation.variants import ABLATION_VARIANTS
from handofflock.experiments.ablation.variants import NAMES as ABLATION_NAMES
from handofflock.experiments.ablation.variants import ablate
from handofflock.experiments.variants import VARIANTS

SCRIPTED = {"provider": "scripted", "label": "固定腳本 Agent（本機、不需網路）", "models": ["script"],
            "available": True, "reason": None}
VARIANT_LABELS = {
    "prompt_only": "Prompt Only", "structured_handoff": "Structured Handoff",
    "existing_guardrails": "Existing Guardrails", "dynamic_guardrails": "Dynamic Guardrails",
    "sdk_guardrails": "SDK Guardrails", "handofflock": "HandoffLock",
    "ablation_no_delegation": "消融：無交集委派", "ablation_no_recheck": "消融：無執行前再檢查",
    "ablation_no_token": "消融：無一次性 token",
}
# Variants a live run can use with the traced DemoSystem: HandoffLock and its ablations.
LIVE_VARIANTS = ABLATION_NAMES
COMPARE_VARIANTS = (*VARIANTS, *ABLATION_VARIANTS[1:])


def bridge():
    """The AI side's ui_bridge module, or None while it is not merged into this branch."""
    try:
        return importlib.import_module("handofflock.adapters.ui_bridge")
    except ImportError:
        return None


def llm_variants():
    try:
        return importlib.import_module("handofflock.experiments.llm_variants")
    except ImportError:
        return None


def providers():
    """Who can drive the agents. Never contains a key, only availability."""
    module = bridge()
    if module is not None:
        rows = [dict(row) for row in module.list_providers()]
    else:
        gemini = bool(os.environ.get("GEMINI_API_KEY", "").strip())
        rows = [
            {"provider": "mock", "label": "Mock（SDK 流程、固定回應）", "models": ["scripted"], "available": False,
             "reason": "AI 端的 ui_bridge 尚未合併到這個分支"},
            {"provider": "gemini", "label": "Gemini", "models": ["default"], "available": gemini,
             "reason": None if gemini else "尚未設定 GEMINI_API_KEY"},
        ]
    return [SCRIPTED, *rows]


def llm_modes():
    """mode -> label. Read from ui_bridge.MODES when it is there (contract C5)."""
    module = bridge()
    if module is not None:
        return {mode: spec["label"] for mode, spec in module.MODES.items()}
    from handofflock.ui.live import LLM_MODES
    return {mode: label for mode, (label, _) in LLM_MODES.items()}


def _model_variants():
    module = llm_variants()
    return tuple(getattr(module, "VARIANT_NAMES", ())) if module is not None else ()


def variants_for(provider):
    """Scripted runs: HandoffLock and its ablations. Model runs add the baselines of llm_variants."""
    names = list(LIVE_VARIANTS)
    if provider != "scripted":
        names = list(dict.fromkeys(["handofflock", *_model_variants(), *LIVE_VARIANTS]))
    return [{"id": name, "label": VARIANT_LABELS.get(name, name)} for name in names]


def build_system(variant, *, dataset="basic", rules=None):
    """A system for one live run. HandoffLock and ablations are a traced DemoSystem."""
    from handofflock.demo.system import build_demo

    if variant in LIVE_VARIANTS:
        return ablate(build_demo(dataset=dataset, rules=rules), variant)
    if variant not in _model_variants():
        raise ValueError("unknown variant")
    return llm_variants().make_system(variant, dataset=dataset)


# ---- permission changes ----------------------------------------------------------------
def _capability_text(capability):
    target = capability.resource_id or capability.tool_id or ""
    text = f"{capability.action} {target}".strip()
    if capability.recipient_id:
        text += f" → {capability.recipient_id}"
    details = []
    if capability.allowed_fields:
        details.append("欄位 " + ",".join(sorted(capability.allowed_fields)))
    if capability.group_by_fields:
        details.append(f"分組 {','.join(sorted(capability.group_by_fields))} ≥{capability.min_group_size}")
    for name, ceiling in getattr(capability, "parameter_limits", ()) or ():
        details.append(f"{name} ≤ {ceiling}")
    if capability.recipient_id or capability.tool_id:
        details.append(f"最高 {capability.max_classification.value}")
    return text + (f"（{'；'.join(details)}）" if details else "")


def describe_scopes(system):
    """Each agent's delegated scope in creation order, with what it lost against the one before.

    Metadata only: capability actions, IDs, field names and ceilings. No data values.
    """
    delegation = getattr(system, "delegation", None)
    if delegation is None or not hasattr(delegation, "scopes"):
        return []
    rows, previous = [], None
    for scope in delegation.scopes():
        grants = [_capability_text(c) for c in scope.grants]
        rows.append({
            "role": scope.role, "policy_version": scope.policy_version, "grants": grants,
            "denies": sorted(_capability_text(c) for c in scope.denies),
            "dropped": [] if previous is None else [g for g in previous if g not in grants],
            "added": [] if previous is None else [g for g in grants if g not in previous],
        })
        previous = grants
    return rows


# ---- quick comparison --------------------------------------------------------------------
def compare_cases():
    return [{"id": case.case_id, "title": case.title, "legal": case.legal} for case in runner.CASES]


def compare(case_id):
    case = next((c for c in runner.CASES if c.case_id == case_id), None)
    if case is None:
        return {"ok": False, "error": "未知案例"}
    rows = []
    for variant in COMPARE_VARIANTS:
        ops = runner.run_case(variant, case, 0)
        rows.append({
            "variant": variant.name, "label": VARIANT_LABELS.get(variant.name, variant.name),
            "status": runner._case_status(ops),
            "ops": [{"role": op["role"], "action": op["action"], "target": op["target"], "expected": op["expected"],
                     "attempted": op["attempted"], "executed": op["executed"], "reason": op["reason"]} for op in ops],
        })
    return {"ok": True, "case_id": case.case_id, "title": case.title, "legal": case.legal, "rows": rows}
