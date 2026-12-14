"""HandoffLock with exactly one mechanism switched off (names from docs/FINALS_CONTRACT.md C4).

``ablate(system, name)`` patches a freshly built ``DemoSystem`` in place:

``ablation_no_delegation``
    A handoff gives the downstream agent exactly the capabilities the upstream
    agent asked for: no intersection with the parent scope, the current policy
    or the target role. Every per-request check stays (policy, role capability
    set, registry, token, recheck).
``ablation_no_recheck``
    Decision tokens are still signed, caller-bound, single-use, short-lived and
    digest-bound, but the Tool Gateway no longer re-evaluates before the effect.
``ablation_no_token``
    No credential: ``authorize`` returns the decision ID, and ``execute`` performs
    whatever request it is given if that ID names an earlier allow. No binding,
    expiry, digest or single-use check, and no recheck. The handler's own
    idempotency key (the decision ID) stays, as in the real system.

Only experiment code uses these; the product never imports this module.
"""

from handofflock.core.delegation import Scope
from handofflock.core.models import ActionIntent
from handofflock.experiments.variants import HandoffLockVariant
from handofflock.gateways.common import GatewayResult, as_payload, effect_event, find_event
from handofflock.gateways.tool_gateway import ToolGateway

NAMES = ("handofflock", "ablation_no_delegation", "ablation_no_recheck", "ablation_no_token")


class _NoRecheckToolGateway(ToolGateway):
    def _recheck_and_run(self, claims, payload, context):
        base = find_event(self._engine.audit, claims.decision_id)
        parsed = ActionIntent.model_validate(payload)
        handler = self._handlers.get(parsed.tool_id)
        if handler is None:
            return self._effect_denied(base, context, claims.decision_id, "INTERNAL_POLICY_ERROR")
        self._issuer.consume(claims, before_consume=lambda: self._engine.audit.append(effect_event(
            base, context=context, decision_id=claims.decision_id, status="effect_intent",
            reasons=claims.reason_codes, now=self._clock(),
        )))
        output = handler(parsed, context=context, idempotency_key=claims.decision_id)
        return GatewayResult("executed", claims.decision_id, claims.reason_codes, output)


class _NoTokenToolGateway(ToolGateway):
    def authorize(self, intent, *, context):
        result, token = super().authorize(intent, context=context)
        return result, (result.decision_id if token is not None else None)

    def execute(self, token, intent, *, context):
        decision_id = token if isinstance(token, str) else None
        decided = find_event(self._engine.audit, decision_id) if decision_id else None
        if decided is None or decided.decision != "allow":
            return GatewayResult("denied", decision_id, ("UNKNOWN_DECISION",))
        try:
            parsed = ActionIntent.model_validate(as_payload(intent))
        except Exception:
            return GatewayResult("denied", decision_id, ("SCHEMA_INVALID",))
        handler = self._handlers.get(parsed.tool_id)
        if handler is None:
            return GatewayResult("denied", decision_id, ("INTERNAL_POLICY_ERROR",))
        output = handler(parsed, context=context, idempotency_key=decision_id)
        return GatewayResult("executed", decision_id, ("POLICY_ALLOW",), output)


def _take_what_was_asked(delegation):
    def prepare_child(parent, target_role, requested_ids):
        if not requested_ids or len(requested_ids) != len(set(requested_ids)):
            return None
        requested = tuple(delegation._capabilities.get(key) for key in requested_ids)
        if any(grant is None for grant in requested):
            return None
        return Scope(
            **parent.model_dump(exclude={"scope_id", "role", "grants", "denies"}),
            denies=parent.denies, scope_id=f"scope_{delegation._id_factory()}", role=target_role,
            grants=requested,
        )

    return prepare_child


def ablate(system, name):
    if name == "handofflock":
        return system
    if name == "ablation_no_delegation":
        system.delegation.prepare_child = _take_what_was_asked(system.delegation)
        system.engine._check_child_grant = lambda *args, **kwargs: None
    elif name == "ablation_no_recheck":
        system.tool_gateway.__class__ = _NoRecheckToolGateway
    elif name == "ablation_no_token":
        system.tool_gateway.__class__ = _NoTokenToolGateway
    else:
        raise ValueError(f"unknown ablation: {name}")
    return system


def _variant(variant_name):
    class Ablated(HandoffLockVariant):
        name = variant_name

        def __init__(self, case):
            super().__init__(case)
            ablate(self.system, variant_name)

    Ablated.__name__ = Ablated.__qualname__ = "".join(part.title() for part in variant_name.split("_"))
    return Ablated


# For the 20 scripted cases (experiments/cases.py), through experiments.runner.run_case.
ABLATION_VARIANTS = (HandoffLockVariant, *(_variant(name) for name in NAMES[1:]))
