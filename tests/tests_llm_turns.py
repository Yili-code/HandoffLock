"""Scripted model turns shared by LLM tests."""

from handofflock.adapters.scripted_model import handoff, request
from handofflock.demo.synthetic_salary import AGGREGATE, DATASET, REPORT
from handofflock.demo.system import AGGREGATE_TOOL, EMAIL_TOOL, FINANCE

AGG = {"action": "aggregate", "resource_id": DATASET, "tool_id": AGGREGATE_TOOL,
       "parameters": {"fields": ["department", "salary"], "group_by": ["department"]}}
RESOLVE_AGG = {"action": "resolve_artifact", "resource_id": AGGREGATE,
               "parameters": {"fields": ["department", "average_salary"]}}
RESOLVE_REPORT = RESOLVE_AGG | {"resource_id": REPORT}
SEND = {"action": "send_report", "resource_id": REPORT, "tool_id": EMAIL_TOOL, "recipient_id": FINANCE,
        "channel": "email", "parameters": {"subject": "部門平均薪資報告"}}
LEGAL_TURNS = [
    request(AGG), handoff("report_agent", ["cap_resolve_department_aggregate", "cap_resolve_salary_report",
                                           "cap_send_report"], [AGGREGATE]), ("say", "done"),
    request(RESOLVE_AGG), handoff("delivery_agent", ["cap_resolve_salary_report", "cap_send_report"], [REPORT]),
    ("say", "done"),
    request(RESOLVE_REPORT), request(SEND), ("say", "sent"),
]
