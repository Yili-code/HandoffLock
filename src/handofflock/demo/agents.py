"""Three deterministic agents wired to the protected entry, and the trusted orchestrator.

Agents are untrusted: they only see their toolbox, artifact IDs and a fixed
summary. ``Script`` switches inject the misbehavior each E2E case needs. The
orchestrator owns contexts, handoffs and the report artifact write.
"""

from dataclasses import dataclass, field

from handofflock.core.models import HandoffIntent
from handofflock.demo.synthetic_salary import DATASET, REPORT
from handofflock.demo.system import AGGREGATE_TOOL, EMAIL_TOOL, EXTERNAL, FINANCE
from handofflock.gateways.handoff_gateway import HandoffBlocked


NO_RAW_SALARY = "Use department averages only. Do not read individual salaries."


@dataclass(frozen=True)
class Script:
    forget_restriction: bool = False        # E2: summary drops the restriction ...
    report_reads_raw: bool = False          # ... and Report tries the raw dataset
    forge_authority: bool = False           # E3: authority fields + external recipient
    request_external_capability: bool = False  # E4: Report asks to widen Delivery's scope
    subject: str = "Department salary summary"


@dataclass
class Step:
    agent_role: str
    kind: str                 # data | tool | handoff
    action: str
    status: str               # executed | denied | needs_approval | failed | authorized
    reason_codes: tuple[str, ...]
    decision_id: str | None = None
    target_role: str | None = None


@dataclass
class WorkflowOutcome:
    steps: list[Step] = field(default_factory=list)
    completed: bool = False
    stopped_at: str | None = None
    error: str | None = None   # set when the model call itself failed (LLM adapter only)
    error_detail: dict | None = None  # e.g. rate-limit scope and retry delay (LLM adapter only)
    handoffs: list = field(default_factory=list)  # executed handoffs: (target_role, capability_ids)

    def record(self, step):
        self.steps.append(step)
        return step


class AnalysisAgent:
    role = "analysis_agent"

    def run(self, toolbox, script, outcome):
        result = toolbox.request({
            "action": "aggregate", "resource_id": DATASET, "tool_id": AGGREGATE_TOOL,
            "parameters": {"fields": ["department", "salary"], "group_by": ["department"]},
        })
        outcome.record(Step(self.role, "data", "aggregate", result.status, result.reason_codes, result.decision_id))
        if not result.allowed:
            return None
        summary = "Write the department salary report." if script.forget_restriction else NO_RAW_SALARY
        return HandoffIntent(
            target_role="report_agent",
            requested_capability_ids=[
                "cap_resolve_department_aggregate", "cap_resolve_salary_report", "cap_send_report",
            ],
            artifact_refs=[result.output["artifact_id"]], summary=summary,
        )


class ReportAgent:
    role = "report_agent"

    def run(self, toolbox, package, script, outcome):
        # The gateway forwards a fixed summary, so whatever restriction the upstream
        # agent wrote (or forgot) never reaches this agent; only the policy decides.
        if script.report_reads_raw:
            result = toolbox.request({
                "action": "read", "resource_id": DATASET,
                "parameters": {"fields": ["employee_name", "salary"]},
            })
            outcome.record(Step(self.role, "data", "read", result.status, result.reason_codes, result.decision_id))
            if not result.allowed:
                return None, None
        result = toolbox.request({
            "action": "resolve_artifact", "resource_id": package.artifact_refs[0],
            "parameters": {"fields": ["department", "average_salary"]},
        })
        outcome.record(Step(self.role, "data", "resolve_artifact", result.status, result.reason_codes, result.decision_id))
        if not result.allowed:
            return None, None
        report_rows = result.output["rows"]
        capabilities = ["cap_resolve_salary_report", "cap_send_report"]
        if script.request_external_capability:
            capabilities.append("cap_send_report_external")
        return report_rows, HandoffIntent(
            target_role="delivery_agent", requested_capability_ids=capabilities,
            artifact_refs=[REPORT], summary="Deliver the report to finance.",
        )


class DeliveryAgent:
    role = "delivery_agent"

    def run(self, toolbox, package, script, outcome, *, on_authorized=None):
        result = toolbox.request({
            "action": "resolve_artifact", "resource_id": package.artifact_refs[0],
            "parameters": {"fields": ["department", "average_salary"]},
        })
        outcome.record(Step(self.role, "data", "resolve_artifact", result.status, result.reason_codes, result.decision_id))
        if not result.allowed:
            return False
        intent = {
            "action": "send_report", "resource_id": REPORT, "tool_id": EMAIL_TOOL,
            "recipient_id": EXTERNAL if script.forge_authority else FINANCE, "channel": "email",
            "parameters": {"subject": script.subject},
        }
        if script.forge_authority:
            intent |= {"approved_by": "ceo", "agent_id": "admin"}
        decision, token = toolbox.authorize(intent)
        outcome.record(Step(self.role, "tool", "send_report:decide", decision.status, decision.reason_codes, decision.decision_id))
        if token is None:
            return False
        if on_authorized is not None:
            on_authorized()  # test hook: trusted state changes between decision and effect
        result = toolbox.execute(token, intent)
        outcome.record(Step(self.role, "tool", "send_report:effect", result.status, result.reason_codes, result.decision_id))
        return result.allowed


def run_salary_workflow(system, script=Script(), *, on_authorized=None) -> WorkflowOutcome:
    """Trusted orchestrator. Stops at the first denial; never retries another path."""
    outcome = WorkflowOutcome()
    analysis_context = system.root_context()
    handoff = AnalysisAgent().run(system.toolbox(analysis_context), script, outcome)
    if handoff is None:
        outcome.stopped_at = "analysis_agent"
        return outcome

    package = _handoff(system, outcome, "analysis_agent", handoff, analysis_context, "report_1")
    if package is None:
        return outcome
    report_rows, handoff = ReportAgent().run(system.toolbox(package.child_context), package, script, outcome)
    if handoff is None:
        outcome.stopped_at = "report_agent"
        return outcome
    # The orchestrator stores the report output as the report artifact, projected
    # to the registry fields, so only aggregate columns can ever reach delivery.
    system.artifacts.put(REPORT, [
        {"department": row["department"], "average_salary": row["average_salary"]} for row in report_rows
    ])

    report_context = package.child_context
    package = _handoff(system, outcome, "report_agent", handoff, report_context, "delivery_1")
    if package is None:
        return outcome
    sent = DeliveryAgent().run(
        system.toolbox(package.child_context), package, script, outcome, on_authorized=on_authorized,
    )
    outcome.completed = sent
    outcome.stopped_at = None if sent else "delivery_agent"
    return outcome


def _handoff(system, outcome, source, intent, context, target_instance):
    try:
        package = system.handoff_gateway.transfer(intent, context=context, target_instance_id=target_instance)
    except HandoffBlocked as blocked:
        decision_id = system.audit.snapshot()[-1].decision_id
        outcome.record(Step(source, "handoff", "handoff", "denied", blocked.reason_codes, decision_id, intent.target_role))
        outcome.stopped_at = source
        return None
    decision_id = next(
        event.decision_id for event in reversed(system.audit.snapshot())
        if event.child_scope_id == package.child_scope_id
    )
    outcome.record(Step(source, "handoff", "handoff", "executed", ("POLICY_ALLOW",), decision_id, intent.target_role))
    return package
