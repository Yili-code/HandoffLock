"""Deterministic, template-based policy extraction for the salary demo.

This is a stand-in for an LLM extractor: it only recognizes the demo phrases
below and always returns an unauthorized draft plus warnings. Anything it does
not recognize becomes a warning, never a rule. It does not claim to understand
arbitrary natural language.
"""

import copy
from dataclasses import dataclass


SAMPLE_REQUEST = "只允許分析部門平均薪資，報告只能寄給財務主管。"
AMBIGUOUS_TERMS = ("適合", "需要的人", "相關", "必要時", "適當", "有需要", "appropriate", "whoever needs")
PRIVATE_FIELDS = ["employee_id", "employee_name"]


def _data_rule(rule_id, effect, roles, actions, resource, allowed, denied, group_by):
    return {
        "rule_id": rule_id, "kind": "data_access", "effect": effect, "subject_roles": roles,
        "requires_human_approval": False, "actions": actions, "resource_ids": [resource],
        "allowed_fields": allowed, "denied_fields": denied, "access_mode": "aggregate_only",
        "group_by_fields": group_by, "min_group_size": 5,
    }


def _tool_rule(rule_id, role, tool, side_effect):
    return {
        "rule_id": rule_id, "kind": "tool_execution", "effect": "allow", "subject_roles": [role],
        "requires_human_approval": False, "actions": ["invoke"], "tool_ids": [tool],
        "max_side_effect": side_effect,
    }


AGGREGATION_RULES = [
    _data_rule("allow_salary_aggregation", "allow", ["analysis_agent"], ["aggregate"],
               "salary_dataset", ["department", "salary"], PRIVATE_FIELDS, ["department"]),
    _data_rule("allow_aggregate_artifact_read", "allow", ["report_agent"], ["resolve_artifact"],
               "artifact_department_aggregate", ["department", "average_salary"],
               PRIVATE_FIELDS + ["salary"], ["department"]),
    _data_rule("allow_report_artifact_read", "allow", ["delivery_agent"], ["resolve_artifact"],
               "artifact_department_salary_report", ["department", "average_salary"],
               PRIVATE_FIELDS + ["salary"], ["department"]),
    _data_rule("deny_raw_salary_read", "deny", ["report_agent", "delivery_agent"], ["read"],
               "salary_dataset", [], PRIVATE_FIELDS + ["salary"], []),
    _tool_rule("allow_salary_aggregate_tool", "analysis_agent", "tool_salary_aggregate", "read"),
]
DELIVERY_RULES = [
    _tool_rule("allow_simulated_email_tool", "delivery_agent", "tool_simulated_email", "external"),
    {
        "rule_id": "allow_internal_report_transfer", "kind": "external_transfer", "effect": "allow",
        "subject_roles": ["delivery_agent"], "requires_human_approval": False, "actions": ["send"],
        "resource_ids": ["artifact_department_salary_report"], "channels": ["email"],
        "recipient_ids": ["recipient_finance_manager"], "max_classification": "internal",
    },
    {
        "rule_id": "allow_finance_manager_receive", "kind": "recipient_permission", "effect": "allow",
        "subject_roles": ["delivery_agent"], "requires_human_approval": False, "actions": ["receive"],
        "recipient_ids": ["recipient_finance_manager"],
        "resource_ids": ["artifact_department_salary_report"], "channels": ["email"],
        "max_classification": "internal",
    },
]


@dataclass(frozen=True)
class ExtractionResult:
    rules: tuple[dict, ...]
    warnings: tuple[str, ...]

    @property
    def can_create_draft(self) -> bool:
        return bool(self.rules)


def extract_policy(text: str) -> ExtractionResult:
    warnings = ["EXTRACTOR_TEMPLATE_ONLY: 只辨識 Demo 範本句型，需由人逐條檢查。"]
    rules: list[dict] = []
    if "平均薪資" in text and "部門" in text:
        rules += AGGREGATION_RULES
    if "財務主管" in text and any(word in text for word in ("寄", "傳", "送")):
        rules += DELIVERY_RULES
    found = [term for term in AMBIGUOUS_TERMS if term in text.lower()]
    if found:
        warnings.append(f"AMBIGUOUS_TERM: {', '.join(found)}；無法對應到已登錄的資料或接收者。")
    if not rules:
        warnings.append("NO_SUPPORTED_CONSTRAINT: 沒有可產生的規則，不會建立草稿。")
    elif rules == DELIVERY_RULES:
        warnings.append("INCOMPLETE: 沒有資料存取規則，分析步驟會被拒絕。")
    # Deep copies so callers cannot mutate the templates.
    return ExtractionResult(tuple(copy.deepcopy(rules)), tuple(warnings))
