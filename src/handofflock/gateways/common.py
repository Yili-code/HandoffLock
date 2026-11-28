"""Shared gateway results and metadata-only effect audit helpers."""

from dataclasses import dataclass, replace
from typing import Any, Literal

from handofflock.core.audit import AuditEvent
from handofflock.core.digests import digest
from handofflock.core.evaluator import EMPTY_DIGEST, has_authority_field
from handofflock.core.models import ActionIntent


# "authorized" only comes from ToolGateway.authorize: a token exists, no effect yet.
Status = Literal["authorized", "executed", "denied", "needs_approval", "failed"]


@dataclass(frozen=True)
class GatewayResult:
    """What an agent gets back. ``output`` never contains credentials or tokens."""

    status: Status
    decision_id: str | None
    reason_codes: tuple[str, ...]
    output: Any = None
    effect_decision_id: str | None = None

    @property
    def allowed(self) -> bool:
        return self.status == "executed"


# Kept for the API contract name used in docs/03_API_CONTRACT.md.
ToolResult = GatewayResult
ToolIntent = ActionIntent


class GatewayRejected(ValueError):
    """Raised by trusted handlers to fail closed with a stable reason code."""


def as_payload(intent) -> dict:
    if isinstance(intent, ActionIntent):
        return intent.model_dump(mode="json")
    if isinstance(intent, dict):
        return intent
    raise GatewayRejected("SCHEMA_INVALID")


def request_digest(payload) -> str:
    """Digest of the normalized intent, matching PolicyEngine.evaluate_payload."""
    if has_authority_field(payload):
        raise GatewayRejected("UNTRUSTED_AUTHORITY_FIELD")
    try:
        return digest(ActionIntent.model_validate(payload).model_dump(mode="json"))
    except Exception as error:
        raise GatewayRejected("SCHEMA_INVALID") from error


def find_event(audit, decision_id):
    for event in reversed(audit.snapshot()):
        if event.decision_id == decision_id and event.effect_status == "not_executed":
            return event
    return None


def effect_event(base: AuditEvent | None, *, context, decision_id, status, reasons, now, digest_value=None):
    """Derive an effect event linked to ``decision_id``; only allowlisted metadata."""
    if base is None:
        return AuditEvent(
            decision_id, now, context.run_id, context.task_id, context.agent_role,
            context.policy_id, context.policy_version, None, None, None, None, None, None,
            None, "deny", tuple(reasons), digest_value or EMPTY_DIGEST, effect_status=status,
        )
    return replace(
        base, decision_id=decision_id, occurred_at=now, reason_codes=tuple(reasons),
        decision="deny" if status == "effect_denied" else base.decision, effect_status=status,
    )
