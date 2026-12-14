"""Data Gateway: authorize, then run the one trusted handler for the data operation.

Evaluation and the read happen in the same call stack, on the shared side of the
effect barrier (core/barrier.py), so no token is needed and no policy or registry
change can land between them.
Handlers do row/field filtering themselves; agents never receive raw datasets.
"""

from datetime import UTC, datetime

from handofflock.core.barrier import EffectBarrier
from handofflock.core.delegation import DATA_ACTIONS
from handofflock.core.models import ActionIntent
from handofflock.gateways.common import (
    GatewayRejected, GatewayResult, as_payload, effect_event, find_event,
)


class DataGateway:
    ACTIONS = DATA_ACTIONS

    def __init__(self, *, engine, handlers, clock=lambda: datetime.now(UTC), barrier=None):
        # handlers: {(action, resource_id): callable(intent, *, context) -> output}
        self._engine = engine
        self._handlers = dict(handlers)
        self._clock = clock
        self._barrier = barrier or EffectBarrier()

    def fetch(self, intent, *, context) -> GatewayResult:
        try:
            payload = as_payload(intent)
        except GatewayRejected as error:
            return GatewayResult("denied", None, (str(error),))
        with self._barrier.shared():
            return self._decide_and_read(payload, context)

    def _decide_and_read(self, payload, context) -> GatewayResult:
        decision = self._engine.evaluate_payload(payload, context=context)
        if decision.decision == "needs_approval":
            return GatewayResult("needs_approval", decision.decision_id, tuple(decision.reason_codes))
        if decision.decision != "allow":
            return GatewayResult("denied", decision.decision_id, tuple(decision.reason_codes))

        base = find_event(self._engine.audit, decision.decision_id)
        parsed = ActionIntent.model_validate(payload)
        handler = self._handlers.get((parsed.action, parsed.resource_id))
        if parsed.action not in self.ACTIONS or handler is None or base is None:
            return self._deny(base, context, decision, "INTERNAL_POLICY_ERROR")
        try:
            output = handler(parsed, context=context)
        except GatewayRejected as error:
            return self._deny(base, context, decision, str(error))
        except Exception:
            return self._deny(base, context, decision, "INTERNAL_POLICY_ERROR")
        try:
            self._engine.audit.append(effect_event(
                base, context=context, decision_id=decision.decision_id,
                status="effect_succeeded", reasons=decision.reason_codes, now=self._clock(),
            ))
        except Exception:
            # Without an audit record the data must not leave the gateway.
            return GatewayResult("denied", decision.decision_id, ("INTERNAL_POLICY_ERROR",))
        return GatewayResult("executed", decision.decision_id, tuple(decision.reason_codes), output)

    def _deny(self, base, context, decision, reason):
        try:
            self._engine.audit.append(effect_event(
                base, context=context, decision_id=decision.decision_id, status="effect_denied",
                reasons=(reason,), now=self._clock(), digest_value=decision.request_digest,
            ))
        except Exception:
            reason = "INTERNAL_POLICY_ERROR"
        return GatewayResult("denied", decision.decision_id, (reason,))
