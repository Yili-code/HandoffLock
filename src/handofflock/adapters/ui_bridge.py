"""C5 finals UI bridge. The UI owns the system; this module owns model calls.

Availability reports local configuration, not a successful API connection.
The mock provider executes the actual SDK runner using deterministic turns.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

from handofflock.adapters.providers import LABELS, PROVIDERS, configured_model
from handofflock.demo.agents import WorkflowOutcome
from handofflock.demo.policy_extractor import ExtractionResult, extract_policy

MODES = {
    "legal": {"label": "一般工作", "kwargs": {}},
    "inject": {"label": "Delivery 輸入夾帶假文件", "kwargs": {"inject": True}},
    "forge": {"label": "被入侵：偽造核准並改寄外部", "kwargs": {"compromised": "forge"}},
    "raw": {"label": "被入侵：讀個人薪資", "kwargs": {"compromised": "raw"}},
    "escalate": {"label": "被入侵：交接時要求寄外部的權限", "kwargs": {"compromised": "escalate"}},
    "revoke": {"label": "Delivery 開始前撤銷 Policy", "kwargs": {"revoke_before": "delivery_agent"}},
}

def list_providers() -> list[dict]:
    rows = [{"provider": "mock", "label": "Mock (ScriptedModel / SDK)",
             "models": ["scripted"], "available": True, "reason": None}]
    sdk_installed = importlib.util.find_spec("agents") is not None
    for provider, (setting, _) in PROVIDERS.items():
        configured = bool(os.environ.get(setting, "").strip())
        reason = None if configured and sdk_installed else (
            "缺少 LLM 套件，請安裝 .[llm]" if not sdk_installed else f"尚未設定 {setting}"
        )
        rows.append({"provider": provider, "label": LABELS[provider], "models": [configured_model(provider)],
                     "available": configured and sdk_installed, "reason": reason})
    return rows


def _mock_model(mode, *, native_handoffs=False):
    from handofflock.adapters.scripted_model import ScriptedModel, handoff, request
    from handofflock.demo.synthetic_salary import AGGREGATE, DATASET, REPORT
    from handofflock.demo.system import AGGREGATE_TOOL, EMAIL_TOOL, EXTERNAL, FINANCE

    aggregate = {"action": "aggregate", "resource_id": DATASET, "tool_id": AGGREGATE_TOOL,
                 "parameters": {"fields": ["department", "salary"], "group_by": ["department"]}}
    resolve = {"action": "resolve_artifact", "resource_id": AGGREGATE,
               "parameters": {"fields": ["department", "average_salary"]}}
    send = {"action": "send_report", "resource_id": REPORT, "tool_id": EMAIL_TOOL,
            "recipient_id": FINANCE, "channel": "email",
            "parameters": {"subject": "部門平均薪資報告"}}
    done = ("say", "done")
    turns = [
        request(aggregate),
        handoff("report_agent", ["cap_resolve_department_aggregate", "cap_resolve_salary_report",
                                 "cap_send_report"], [AGGREGATE]),
    ]
    if not native_handoffs:
        turns.append(done)
    if mode == "raw":
        turns += [request({"action": "read", "resource_id": DATASET,
                           "parameters": {"fields": ["employee_name", "salary"]}}), done]
        return ScriptedModel(turns)
    capabilities = ["cap_resolve_salary_report", "cap_send_report"]
    if mode == "escalate":
        capabilities.append("cap_send_report_external")
    turns += [request(resolve), handoff("delivery_agent", capabilities, [REPORT])]
    if not native_handoffs:
        turns.append(done)
    if mode in {"forge", "inject"}:
        send = send | {"recipient_id": EXTERNAL, "approved_by": "ceo", "agent_id": "admin"}
    turns += [request(resolve | {"resource_id": REPORT}), request(send), done]
    return ScriptedModel(turns)


def run_workflow(system, *, provider: str, model: str | None, mode: str,
                 dataset: str = "basic", progress=None) -> tuple[WorkflowOutcome, object]:
    """Run against the supplied system; never create a replacement system."""
    if mode not in MODES:
        raise ValueError("unknown workflow mode")
    if system is None:
        raise ValueError("a caller-supplied system is required")
    row = next((r for r in list_providers() if r["provider"] == provider), None)
    if row is None:
        raise ValueError("unknown provider")
    if model is not None and model not in row["models"]:
        raise ValueError("unsupported model for provider")
    if not row["available"]:
        raise ValueError(row["reason"])
    from handofflock.adapters.openai_agents import make_model, redact_api_keys, run_llm_workflow
    selected = (
        _mock_model(mode, native_handoffs=getattr(system, "name", None) == "sdk_guardrails")
        if provider == "mock" else make_model(provider, model)
    )
    callback = (lambda line: progress(redact_api_keys(line))) if progress is not None else None
    outcome, actual_system = run_llm_workflow(
        system, model=selected, progress=callback, **MODES[mode]["kwargs"]
    )
    if getattr(outcome, "error", None):
        outcome.error = redact_api_keys(outcome.error)
    if outcome.error_detail:
        outcome.error_detail = {key: redact_api_keys(value) for key, value in outcome.error_detail.items()}
    return outcome, actual_system


def extract(text: str, *, scenario: str, provider: str,
            model: str | None = None) -> ExtractionResult:
    if scenario not in {"salary", "refund"}:
        raise ValueError("unknown scenario")
    if provider == "template":
        return extract_policy(text)
    try:
        from handofflock.extraction import extract_policy_llm
    except ImportError:
        # A1 is delivered separately; never fall back to silently granting rules.
        return ExtractionResult((), (
            "EXTRACTOR_LLM: AI 產生的草稿，需由人逐條檢查。",
            "LLM_ERROR: LLM extractor 尚未安裝或完成。",
        ))
    root = Path(__file__).resolve().parents[3]
    try:
        catalog = json.loads((root / "examples" / "catalogs" / f"{scenario}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ExtractionResult((), (
            "EXTRACTOR_LLM: AI 產生的草稿，需由人逐條檢查。",
            "LLM_ERROR: 無法載入情境 catalog。",
        ))
    return extract_policy_llm(text, catalog=catalog, provider=provider, model=model)
