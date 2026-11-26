"""Metadata-only audit storage for policy decisions."""

from dataclasses import dataclass
from datetime import datetime
from threading import RLock


@dataclass(frozen=True)
class AuditEvent:
    decision_id: str
    occurred_at: datetime
    run_id: str
    task_id: str
    agent_role: str
    policy_id: str | None
    policy_version: int | None
    policy_hash: str | None
    scope_hash: str | None
    action: str | None
    resource_id: str | None
    tool_id: str | None
    recipient_id: str | None
    target_role: str | None
    decision: str
    reason_codes: tuple[str, ...]
    request_digest: str
    child_scope_id: str | None = None
    effect_status: str = "not_executed"


class AuditLog:
    def __init__(self):
        self._events = []
        self._lock = RLock()

    def append(self, event: AuditEvent) -> None:
        with self._lock:
            self._events.append(event)

    def snapshot(self) -> tuple[AuditEvent, ...]:
        with self._lock:
            return tuple(self._events)
