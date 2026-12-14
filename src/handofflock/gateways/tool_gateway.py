"""Tool Gateway: decide, issue a single-use token, and recheck right before the effect.

Order inside ``execute`` (docs/03_API_CONTRACT.md section 5):
1. verify token signature, caller binding, expiry, request digest, unused nonce
2. re-evaluate against the current active policy, scope and registries
3. under one lock: audit ``effect_intent`` and consume the nonce
4. call the idempotent handler; audit ``effect_succeeded`` or ``effect_failed``

Steps 2-4 run on the shared side of the effect barrier (core/barrier.py), and
policy activation, revocation and registry changes take its exclusive side. So
no change can land between the recheck and the effect inside this process.
"""

import asyncio
from datetime import UTC, datetime, timedelta

from handofflock.core.barrier import EffectBarrier
from handofflock.core.models import ActionIntent
from handofflock.gateways.common import (
    GatewayRejected, GatewayResult, as_payload, effect_event, find_event, request_digest,
)
from handofflock.gateways.tokens import TokenIssuer, TokenRejected


class ToolGateway:
    ACTIONS = frozenset({"invoke", "send_report"})

    def __init__(
        self, *, engine, handlers, issuer=None, clock=lambda: datetime.now(UTC),
        token_ttl=timedelta(seconds=5), barrier=None,
    ):
        # handlers: {tool_id: callable(intent, *, context, idempotency_key) -> metadata}
        self._engine = engine
        self._handlers = dict(handlers)
        self._issuer = issuer or TokenIssuer()
        self._clock = clock
        self._ttl = token_ttl
        self._barrier = barrier or EffectBarrier()

    @property
    def issuer(self):
        return self._issuer

    # ---- phase 1: decision -------------------------------------------------
    def authorize(self, intent, *, context):
        """Return ``(result, token)``. Only an ``allow`` yields a token."""
        try:
            payload = as_payload(intent)
        except GatewayRejected as error:
            return GatewayResult("denied", None, (str(error),)), None
        decision = self._engine.evaluate_payload(payload, context=context)
        reasons = tuple(decision.reason_codes)
        if decision.decision == "needs_approval":
            return GatewayResult("needs_approval", decision.decision_id, reasons), None
        if decision.decision != "allow":
            return GatewayResult("denied", decision.decision_id, reasons), None
        base = find_event(self._engine.audit, decision.decision_id)
        if payload.get("action") not in self.ACTIONS or base is None or base.policy_hash is None:
            return self._effect_denied(base, context, decision.decision_id, "SCHEMA_INVALID"
                                       if base is not None else "INTERNAL_POLICY_ERROR"), None
        now = self._clock()
        token = self._issuer.issue(
            decision_id=decision.decision_id, run_id=context.run_id, task_id=context.task_id,
            agent_instance_id=context.agent_instance_id, agent_role=context.agent_role,
            policy_id=context.policy_id, policy_version=context.policy_version,
            policy_hash=base.policy_hash, delegation_scope_id=context.delegation_scope_id,
            scope_hash=base.scope_hash, registry_version=self._engine.registry.version,
            request_digest=decision.request_digest, reason_codes=reasons,
            issued_at=now.isoformat(), expires_at=min(now + self._ttl, decision.expires_at).isoformat(),
        )
        return GatewayResult("authorized", decision.decision_id, reasons), token

    # ---- phase 2: effect ---------------------------------------------------
    def execute(self, token, intent, *, context) -> GatewayResult:
        decision_id = getattr(getattr(token, "claims", None), "decision_id", None)
        try:
            payload = as_payload(intent)
            digest_value = request_digest(payload)
            claims = self._issuer.verify(token, context=context, request_digest=digest_value, now=self._clock())
        except (GatewayRejected, TokenRejected) as error:
            return self._effect_denied(None, context, decision_id or "dec_unbound_token", str(error))

        with self._barrier.shared():
            return self._recheck_and_run(claims, payload, context)

    def _recheck_and_run(self, claims, payload, context) -> GatewayResult:
        base = find_event(self._engine.audit, claims.decision_id)
        recheck = self._engine.evaluate_payload(payload, context=context)
        recheck_event = find_event(self._engine.audit, recheck.decision_id)
        if recheck.decision != "allow":
            return self._effect_denied(base, context, claims.decision_id, *recheck.reason_codes)
        if recheck_event is None or recheck_event.policy_hash != claims.policy_hash:
            return self._effect_denied(base, context, claims.decision_id, "POLICY_VERSION_STALE")
        if recheck_event.scope_hash != claims.scope_hash:
            return self._effect_denied(base, context, claims.decision_id, "DELEGATION_ESCALATION")

        parsed = ActionIntent.model_validate(payload)
        handler = self._handlers.get(parsed.tool_id)
        if handler is None:
            return self._effect_denied(base, context, claims.decision_id, "INTERNAL_POLICY_ERROR")
        try:
            self._issuer.consume(claims, before_consume=lambda: self._engine.audit.append(effect_event(
                base, context=context, decision_id=claims.decision_id, status="effect_intent",
                reasons=claims.reason_codes, now=self._clock(),
            )))
        except TokenRejected as error:
            return self._effect_denied(base, context, claims.decision_id, str(error))
        except Exception:
            return self._effect_denied(base, context, claims.decision_id, "INTERNAL_POLICY_ERROR")

        try:
            output = handler(parsed, context=context, idempotency_key=claims.decision_id)
            status, result_status = "effect_succeeded", "executed"
        except Exception:
            output, status, result_status = None, "effect_failed", "failed"
        try:
            self._engine.audit.append(effect_event(
                base, context=context, decision_id=claims.decision_id, status=status,
                reasons=claims.reason_codes, now=self._clock(),
            ))
        except Exception:
            pass  # the effect already happened; the effect_intent record remains
        return GatewayResult(
            result_status, claims.decision_id, claims.reason_codes, output,
            effect_decision_id=recheck.decision_id,
        )

    # ---- one call: authorize then execute ------------------------------------
    def run(self, intent, *, context) -> GatewayResult:
        result, token = self.authorize(intent, context=context)
        if token is None:
            return result
        return self.execute(token, intent, context=context)

    async def execute_guarded_tool(self, intent, *, context) -> GatewayResult:
        return await asyncio.to_thread(self.run, intent, context=context)

    def _effect_denied(self, base, context, decision_id, *reasons):
        reasons = reasons or ("INTERNAL_POLICY_ERROR",)
        try:
            self._engine.audit.append(effect_event(
                base, context=context, decision_id=decision_id, status="effect_denied",
                reasons=reasons, now=self._clock(),
            ))
        except Exception:
            reasons = ("INTERNAL_POLICY_ERROR",)
        return GatewayResult("denied", decision_id, tuple(reasons))
