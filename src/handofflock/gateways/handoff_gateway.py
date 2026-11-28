"""Handoff Gateway: authorize the transfer before the next agent exists.

The receiving agent gets a new trusted context (built here, not by a model),
the approved artifact IDs and a fixed summary. Conversation history, tool
outputs and the upstream model's free-text summary are never forwarded.
"""

from dataclasses import dataclass

from handofflock.core.models import TrustedExecutionContext


class HandoffBlocked(RuntimeError):
    """Raised before any child scope or downstream agent is created."""

    def __init__(self, reason_codes):
        super().__init__(",".join(reason_codes))
        self.reason_codes = tuple(reason_codes)


@dataclass(frozen=True)
class HandoffPackage:
    child_context: TrustedExecutionContext
    artifact_refs: tuple[str, ...]
    summary: str
    child_scope_id: str


class HandoffGateway:
    def __init__(self, *, engine, artifacts):
        self._engine = engine
        self._artifacts = artifacts

    def transfer(self, intent, *, context, target_instance_id: str) -> HandoffPackage:
        payload = intent.model_dump(mode="json") if hasattr(intent, "model_dump") else intent
        result = self._engine.validate_handoff_payload(payload, context=context)
        if result.decision != "allow":
            raise HandoffBlocked(result.reason_codes)
        missing = [ref for ref in result.forwarded_artifacts if not self._artifacts.exists(ref)]
        if missing:
            # Approved references must point at artifacts that already exist.
            raise HandoffBlocked(("REGISTRY_ENTRY_UNKNOWN",))
        child = TrustedExecutionContext(
            run_id=context.run_id, task_id=context.task_id,
            agent_instance_id=target_instance_id, agent_role=result.target_role,
            policy_id=context.policy_id, policy_version=result.policy_version,
            delegation_scope_id=result.child_scope_id,
            authenticated_human_principal=context.authenticated_human_principal,
        )
        return HandoffPackage(
            child, tuple(result.forwarded_artifacts), result.sanitized_summary, result.child_scope_id,
        )
