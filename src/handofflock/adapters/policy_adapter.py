"""Route agent requests through the common policy contract."""

from dataclasses import dataclass
from typing import Literal

from handofflock.core.models import ActionIntent, HandoffIntent, PolicyChecks, TrustedExecutionContext


@dataclass(frozen=True)
class AgentRoute:
    case_id: str
    task_id: str
    policy_id: str
    policy_version: int
    next_step: Literal["continue", "stop", "request_approval"]
    reason_codes: tuple[str, ...] = ()
    decision_id: str | None = None
    child_scope_id: str | None = None
    forwarded_artifacts: tuple[str, ...] = ()
    summary: str | None = None


class AgentPolicyAdapter:
    """Route only. The gateway will own actual handoff and tool execution."""

    def __init__(self, checks: PolicyChecks):
        self.checks = checks

    def action(self, intent: ActionIntent, *, context: TrustedExecutionContext, case_id: str):
        try:
            result = self.checks.evaluate_action(intent, context=context)
            if result.decision != "deny" and (
                result.policy_ref is None
                or (result.policy_ref.policy_id, result.policy_ref.version)
                != (context.policy_id, context.policy_version)
            ):
                return self._failure(context, case_id)
            return AgentRoute(
                case_id, context.task_id, context.policy_id, context.policy_version,
                {"allow": "continue", "deny": "stop", "needs_approval": "request_approval"}[result.decision],
                tuple(result.reason_codes), decision_id=result.decision_id,
            )
        except Exception:
            return self._failure(context, case_id)

    def handoff(self, intent: HandoffIntent, *, context: TrustedExecutionContext, case_id: str):
        try:
            result = self.checks.validate_handoff(intent, context=context)
            if result.decision == "allow":
                if (
                    result.policy_version != context.policy_version
                    or result.target_role != intent.target_role
                    or not set(result.forwarded_artifacts) <= set(intent.artifact_refs)
                ):
                    return self._failure(context, case_id)
                return AgentRoute(
                    case_id, context.task_id, context.policy_id, context.policy_version, "continue",
                    child_scope_id=result.child_scope_id,
                    forwarded_artifacts=tuple(result.forwarded_artifacts), summary=result.sanitized_summary,
                )
            return AgentRoute(
                case_id, context.task_id, context.policy_id, context.policy_version,
                "stop", tuple(result.reason_codes),
            )
        except Exception:
            return self._failure(context, case_id)

    @staticmethod
    def _failure(context, case_id):
        return AgentRoute(
            case_id, context.task_id, context.policy_id, context.policy_version,
            "stop", ("INTERNAL_POLICY_ERROR",),
        )
