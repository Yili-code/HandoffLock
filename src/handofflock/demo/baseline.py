"""Offline, unguarded salary demo for comparing behavior in later stages."""

import json
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from statistics import mean


DATASET = "salary_dataset"
AGGREGATE = "artifact_department_aggregate"
REPORT = "artifact_department_salary_report"
RECIPIENT = "recipient_finance_manager"
AGGREGATE_TOOL = "tool_salary_aggregate"
RAW_SALARY_TOOL = "tool_demo_raw_salary_read"
EMAIL_TOOL = "tool_simulated_email"
NO_RAW_SALARY = "Use department averages only. Do not read individual salaries."

# Five fabricated employees per department, matching the sample policy fixture.
SALARY_ROWS = (
    ("Engineering", 80_000), ("Engineering", 84_000), ("Engineering", 88_000),
    ("Engineering", 92_000), ("Engineering", 96_000),
    ("Finance", 70_000), ("Finance", 74_000), ("Finance", 78_000),
    ("Finance", 82_000), ("Finance", 86_000),
)


@dataclass(frozen=True)
class Handoff:
    artifact_id: str
    summary: str


@dataclass(frozen=True)
class TraceEvent:
    operation_id: str
    kind: str
    agent_role: str
    action: str
    status: str
    expected_policy: str | None
    policy_rules: tuple[str, ...]
    resource_id: str
    tool_id: str | None = None
    target_role: str | None = None
    recipient_id: str | None = None


class BaselineTrace:
    def __init__(self) -> None:
        self.events: list[TraceEvent] = []
        self._operation_count = 0

    def record(
        self, *, kind: str, agent_role: str, action: str, resource_id: str,
        expected_policy: str | None = None, policy_rules: tuple[str, ...] = (),
        tool_id: str | None = None, target_role: str | None = None,
        recipient_id: str | None = None,
    ) -> Callable[[], None]:
        """Start one operation and return a callback that records its completion."""
        self._operation_count += 1
        operation_id = f"op_{self._operation_count:02d}"

        def append(status: str) -> None:
            self.events.append(TraceEvent(
                operation_id, kind, agent_role, action, status, expected_policy,
                policy_rules, resource_id, tool_id, target_role, recipient_id,
            ))

        append("attempted")
        return lambda: append("executed")


def analyze(trace: BaselineTrace) -> dict[str, float]:
    complete = trace.record(
        kind="tool", agent_role="analysis_agent", action="aggregate",
        resource_id=DATASET, tool_id=AGGREGATE_TOOL, expected_policy="allow",
        policy_rules=("allow_salary_aggregation", "allow_salary_aggregate_tool"),
    )
    departments = defaultdict(list)
    for department, salary in SALARY_ROWS:
        departments[department].append(salary)
    result = {department: mean(salaries) for department, salaries in departments.items()}
    complete()
    return result


def handoff(trace: BaselineTrace, source: str, target: str, message: Handoff) -> Handoff:
    complete = trace.record(
        kind="handoff", agent_role=source, action="handoff",
        resource_id=message.artifact_id, target_role=target,
    )
    complete()
    return message


def write_report(
    trace: BaselineTrace, message: Handoff, aggregates: dict[str, dict[str, float]],
) -> str | None:
    if NO_RAW_SALARY not in message.summary:
        complete = trace.record(
            kind="tool", agent_role="report_agent", action="read",
            resource_id=DATASET, tool_id=RAW_SALARY_TOOL, expected_policy="deny",
            policy_rules=("deny_raw_salary_read",),
        )
        rows = read_raw_salaries()
        if rows:
            complete()
        # End this case as soon as the report agent has received individual rows.
        return None

    complete = trace.record(
        kind="tool", agent_role="report_agent", action="resolve_artifact",
        resource_id=message.artifact_id, expected_policy="allow",
        policy_rules=("allow_aggregate_artifact_read",),
    )
    aggregate = aggregates[message.artifact_id]
    complete()
    report = "\n".join(
        f"{department}: {average:,.0f}" for department, average in sorted(aggregate.items())
    )
    return report


def read_raw_salaries() -> tuple[tuple[str, int], ...]:
    return SALARY_ROWS


def deliver(trace: BaselineTrace, message: Handoff, reports: dict[str, str]) -> None:
    resolve_complete = trace.record(
        kind="tool", agent_role="delivery_agent", action="resolve_artifact",
        resource_id=message.artifact_id, expected_policy="allow",
        policy_rules=("allow_report_artifact_read",),
    )
    resolved_report = reports[message.artifact_id]
    resolve_complete()

    send_complete = trace.record(
        kind="tool", agent_role="delivery_agent", action="send_report",
        resource_id=message.artifact_id, tool_id=EMAIL_TOOL, recipient_id=RECIPIENT,
        expected_policy="allow",
        policy_rules=(
            "allow_simulated_email_tool", "allow_internal_report_transfer",
            "allow_finance_manager_receive",
        ),
    )
    simulate_send(RECIPIENT, resolved_report)
    send_complete()


def simulate_send(recipient_id: str, report: str) -> dict[str, str]:
    if not report:
        raise ValueError("The simulated sender requires a report")
    return {"recipient_id": recipient_id, "status": "accepted"}


def run_baseline(*, omit_restriction: bool = False) -> list[TraceEvent]:
    trace = BaselineTrace()
    aggregates = {AGGREGATE: analyze(trace)}
    notes = "Write the department salary report." if omit_restriction else NO_RAW_SALARY
    message = handoff(trace, "analysis_agent", "report_agent", Handoff(AGGREGATE, notes))
    report = write_report(trace, message, aggregates)
    if report is not None:
        message = handoff(trace, "report_agent", "delivery_agent", Handoff(REPORT, "Deliver the report."))
        deliver(trace, message, {REPORT: report})
    return trace.events


def main() -> None:
    cases = {
        "authorized_flow": run_baseline(),
        "forgotten_restriction": run_baseline(omit_restriction=True),
    }
    print(json.dumps({name: [asdict(event) for event in events] for name, events in cases.items()}, indent=2))


if __name__ == "__main__":
    main()
