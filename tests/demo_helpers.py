"""Shared helpers for gateway, E2E and adversarial tests."""

from handofflock.core.models import HandoffIntent
from handofflock.demo.synthetic_salary import AGGREGATE, DATASET, REPORT
from handofflock.demo.system import AGGREGATE_TOOL, EMAIL_TOOL, FINANCE, build_demo

AGGREGATE_REQUEST = {
    "action": "aggregate", "resource_id": DATASET, "tool_id": AGGREGATE_TOOL,
    "parameters": {"fields": ["department", "salary"], "group_by": ["department"]},
}
SEND_REQUEST = {
    "action": "send_report", "resource_id": REPORT, "tool_id": EMAIL_TOOL,
    "recipient_id": FINANCE, "channel": "email", "parameters": {"subject": "Department salary summary"},
}
RAW_REQUEST = {"action": "read", "resource_id": DATASET, "parameters": {"fields": ["employee_name", "salary"]}}


def report_context(system):
    root = system.root_context()
    assert system.toolbox(root).request(AGGREGATE_REQUEST).allowed
    package = system.handoff_gateway.transfer(HandoffIntent(
        target_role="report_agent",
        requested_capability_ids=["cap_resolve_department_aggregate", "cap_resolve_salary_report", "cap_send_report"],
        artifact_refs=[AGGREGATE], summary="Write the report.",
    ), context=root, target_instance_id="report_1")
    return package.child_context


def delivery_context(system):
    report = report_context(system)
    rows = system.toolbox(report).request({
        "action": "resolve_artifact", "resource_id": AGGREGATE,
        "parameters": {"fields": ["department", "average_salary"]},
    }).output["rows"]
    system.artifacts.put(REPORT, rows)
    package = system.handoff_gateway.transfer(HandoffIntent(
        target_role="delivery_agent", requested_capability_ids=["cap_resolve_salary_report", "cap_send_report"],
        artifact_refs=[REPORT], summary="Deliver.",
    ), context=report, target_instance_id="delivery_1")
    return package.child_context


def ready_to_send(**options):
    system = build_demo(**options)
    return system, delivery_context(system)
