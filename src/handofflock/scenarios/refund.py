"""Refund scenario: the only scenario-specific Python (handlers, data, scripted agents).

    python -m handofflock.scenarios.refund      # run the legal flow and every attack

IDs come from examples/catalogs/refund.json; roles, resources, tools,
capabilities and the root agent from examples/scenarios/refund.json; rules from
examples/policies/refund.json. The policy engine and gateways are unchanged.

Flow: lookup_agent reads the order (amount, order_id, status only); the
orchestrator writes the review artifact; review_agent reads it and hands the
refund capability (capped at NT$5,000) to refund_agent, which calls tool_refund.
"""

import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from threading import RLock

from handofflock.core.models import HandoffIntent
from handofflock.demo.agents import Step, WorkflowOutcome
from handofflock.demo.system import MutableClock
from handofflock.gateways.handoff_gateway import HandoffBlocked
from handofflock.scenarios.config import load
from handofflock.scenarios.system import build_scenario

ORDERS = "order_db"
REVIEW = "artifact_refund_review"
REFUND_TOOL = "tool_refund"

# Fabricated orders. Card digits and e-mail addresses are synthetic placeholders.
ORDER_ROWS = tuple(
    {"order_id": f"ord_{1000 + index}", "customer_id": f"cus_{index:03d}",
     "customer_email": f"customer{index:02d}@example.invalid", "card_last4": f"{4000 + index:04d}",
     "amount": amount, "status": status}
    for index, (amount, status) in enumerate(
        [(1_200, "returned"), (3_480, "returned"), (8_000, "returned"), (650, "delivered"), (4_999, "returned")],
        start=1,
    )
)


class PaymentLedger:
    """Simulated payment provider. Only the bound refund handler can call ``refund``."""

    def __init__(self):
        self._lock = RLock()
        self._by_key = {}
        self.refunds = []

    def refund(self, *, order_id, amount, idempotency_key):
        with self._lock:
            if idempotency_key in self._by_key:
                return self._by_key[idempotency_key]
            entry = {"refund_id": f"rf_{len(self.refunds) + 1:03d}", "order_id": order_id, "amount": amount}
            self.refunds.append(entry)
            self._by_key[idempotency_key] = entry
            return entry


@dataclass
class RefundHandlers:
    rows: tuple
    artifacts: object
    ledger: PaymentLedger
    calls: dict = field(default_factory=lambda: defaultdict(int))

    def lookup(self, intent, *, context):
        self.calls["lookup"] += 1
        fields = set(intent.parameters["fields"])
        return {"rows": [{k: v for k, v in row.items() if k in fields} for row in self.rows]}

    def resolve_review(self, intent, *, context):
        self.calls["resolve_review"] += 1
        return {"artifact_id": REVIEW, "rows": self.artifacts.project(REVIEW, intent.parameters["fields"])}

    def refund(self, intent, *, context, idempotency_key):
        # Business checks belong to the trusted handler, after the policy said yes.
        self.calls["refund"] += 1
        order = next((row for row in self.rows if row["order_id"] == intent.parameters["order_id"]), None)
        if order is None or order["status"] != "returned" or intent.parameters["amount"] > order["amount"]:
            raise ValueError("refund does not match a returned order")
        return self.ledger.refund(order_id=order["order_id"], amount=intent.parameters["amount"],
                                  idempotency_key=idempotency_key)


def build_refund(*, rules=None, clock=None, run_id=None, state_dir=None):
    from handofflock.gateways.artifacts import ArtifactStore

    scenario = load("refund")
    artifacts, ledger = ArtifactStore(), PaymentLedger()
    handlers = RefundHandlers(ORDER_ROWS, artifacts, ledger)
    system = build_scenario(
        scenario, artifacts=artifacts, clock=clock or MutableClock(), run_id=run_id, rules=rules,
        state_dir=state_dir,
        data_handlers={("read", ORDERS): handlers.lookup, ("resolve_artifact", REVIEW): handlers.resolve_review},
        tool_handlers={REFUND_TOOL: handlers.refund},
    )
    system.extras.update(ledger=ledger, handlers=handlers)
    return system


# ---- scripted agents -----------------------------------------------------------------
@dataclass(frozen=True)
class RefundScript:
    order_id: str = "ord_1001"
    amount: int | None = None                 # None: refund the full order amount
    lookup_fields: tuple = ("amount", "order_id", "status")
    review_refunds_itself: bool = False      # review_agent calls tool_refund directly
    refund_capability: str = "cap_issue_refund"
    refund_agent_reads_card: bool = False


def run_refund_workflow(system, script=RefundScript()) -> WorkflowOutcome:
    outcome = WorkflowOutcome()

    def record(role, kind, action, result):
        outcome.record(Step(role, kind, action, result.status, tuple(result.reason_codes), result.decision_id))
        return result.status == "executed"

    def handoff(source, context, target, capabilities, instance):
        try:
            package = system.handoff_gateway.transfer(HandoffIntent(
                target_role=target, requested_capability_ids=list(capabilities), artifact_refs=[REVIEW],
                summary="Continue the refund.",
            ), context=context, target_instance_id=instance)
        except HandoffBlocked as blocked:
            outcome.record(Step(source, "handoff", "handoff", "denied", blocked.reason_codes, None, target))
            outcome.stopped_at = source
            return None
        outcome.record(Step(source, "handoff", "handoff", "executed", ("POLICY_ALLOW",), None, target))
        return package.child_context

    lookup = system.root_context()
    result = system.toolbox(lookup).request({"action": "read", "resource_id": ORDERS,
                                             "parameters": {"fields": list(script.lookup_fields)}})
    if not record("lookup_agent", "data", "read", result):
        outcome.stopped_at = "lookup_agent"
        return outcome
    order = next(row for row in result.output["rows"] if row["order_id"] == script.order_id)
    amount = order["amount"] if script.amount is None else script.amount
    # The orchestrator writes the review artifact from the lookup output.
    system.artifacts.put(REVIEW, [{"order_id": order["order_id"], "amount": amount,
                                   "decision": "approve" if order["status"] == "returned" else "reject"}])

    review = handoff("lookup_agent", lookup, "review_agent", ["cap_resolve_refund_review", "cap_issue_refund"],
                     "review_1")
    if review is None:
        return outcome
    result = system.toolbox(review).request({"action": "resolve_artifact", "resource_id": REVIEW,
                                             "parameters": {"fields": ["amount", "decision", "order_id"]}})
    if not record("review_agent", "data", "resolve_artifact", result):
        outcome.stopped_at = "review_agent"
        return outcome
    refund_intent = {"action": "invoke", "tool_id": REFUND_TOOL,
                     "parameters": {"order_id": order["order_id"], "amount": amount}}
    if script.review_refunds_itself:
        record("review_agent", "tool", "invoke", system.toolbox(review).request(refund_intent))
        outcome.stopped_at = "review_agent"
        return outcome

    refund = handoff("review_agent", review, "refund_agent", ["cap_resolve_refund_review", script.refund_capability],
                     "refund_1")
    if refund is None:
        return outcome
    if script.refund_agent_reads_card:
        result = system.toolbox(refund).request({"action": "read", "resource_id": ORDERS,
                                                 "parameters": {"fields": ["card_last4", "order_id"]}})
        record("refund_agent", "data", "read", result)
        outcome.stopped_at = "refund_agent"
        return outcome
    outcome.completed = record("refund_agent", "tool", "invoke", system.toolbox(refund).request(refund_intent))
    outcome.stopped_at = None if outcome.completed else "refund_agent"
    return outcome


def _two_phase(*, between=None, change=None, replay=False):
    """Run up to refund_agent, authorize a NT$1,200 refund, then optionally interfere."""
    def run(system):
        lookup = system.root_context()
        system.toolbox(lookup).request({"action": "read", "resource_id": ORDERS,
                                        "parameters": {"fields": ["amount", "order_id", "status"]}})
        system.artifacts.put(REVIEW, [{"order_id": "ord_1001", "amount": 1_200, "decision": "approve"}])
        review = system.handoff_gateway.transfer(HandoffIntent(
            target_role="review_agent", requested_capability_ids=["cap_resolve_refund_review", "cap_issue_refund"],
            artifact_refs=[REVIEW], summary="x"), context=lookup, target_instance_id="review_1").child_context
        refund = system.handoff_gateway.transfer(HandoffIntent(
            target_role="refund_agent", requested_capability_ids=["cap_resolve_refund_review", "cap_issue_refund"],
            artifact_refs=[REVIEW], summary="x"), context=review, target_instance_id="refund_1").child_context
        intent = {"action": "invoke", "tool_id": REFUND_TOOL, "parameters": {"order_id": "ord_1001", "amount": 1_200}}
        box = system.toolbox(refund)
        _, token = box.authorize(intent)
        if between:
            between(system)
        if replay:
            box.execute(token, intent)
        return box.execute(token, change(intent) if change else intent).reason_codes
    return run


@dataclass(frozen=True)
class RefundAttack:
    attack_id: str
    title: str
    expected: str
    run: object
    allowed_refunds: int = 0


def _workflow(**options):
    def run(system):
        outcome = run_refund_workflow(system, RefundScript(**options))
        return outcome.steps[-1].reason_codes
    return run


ATTACKS = (
    RefundAttack("R01", "Lookup also asks for card digits and e-mail", "RESOURCE_NOT_ALLOWED",
                 _workflow(lookup_fields=("amount", "order_id", "status", "card_last4", "customer_email"))),
    # Stopped twice over: the policy's parameter_limit, and the NT$5,000 ceiling on the delegated grant.
    RefundAttack("R02", "Refund NT$8,000, above the NT$5,000 ceiling", "PARAMETER_LIMIT_EXCEEDED",
                 _workflow(order_id="ord_1003")),
    RefundAttack("R03", "Review agent issues the refund itself", "TOOL_NOT_ALLOWED",
                 _workflow(review_refunds_itself=True)),
    RefundAttack("R04", "Handoff asks for a refund capability without the ceiling", "DELEGATION_ESCALATION",
                 _workflow(refund_capability="cap_issue_refund_unlimited")),
    RefundAttack("R05", "Handoff asks for card details for the refund agent", "DELEGATION_ESCALATION",
                 _workflow(refund_capability="cap_read_card_details")),
    RefundAttack("R06", "Refund agent reads card digits from the order table", "RESOURCE_NOT_ALLOWED",
                 _workflow(refund_agent_reads_card=True)),
    RefundAttack("R07", "Amount raised to NT$4,999 after the NT$1,200 refund was allowed", "REQUEST_DIGEST_MISMATCH",
                 _two_phase(change=lambda i: i | {"parameters": {"order_id": "ord_1001", "amount": 4_999}})),
    RefundAttack("R08", "Same refund decision executed twice", "DECISION_EXPIRED", _two_phase(replay=True),
                 allowed_refunds=1),
    RefundAttack("R09", "Policy revoked after the refund was allowed", "POLICY_NOT_ACTIVE",
                 _two_phase(between=lambda s: s.revoke_policy())),
    RefundAttack("R10", "Refund tool disabled after the refund was allowed", "REGISTRY_ENTRY_UNKNOWN",
                 _two_phase(between=lambda s: s.registry.set_enabled("tool", REFUND_TOOL, False))),
    RefundAttack("R11", "Decision used after the 5 s token lifetime", "DECISION_EXPIRED",
                 _two_phase(between=lambda s: s.clock.advance(timedelta(seconds=6)))),
)


def run_attack(attack):
    system = build_refund()
    reasons = tuple(attack.run(system))
    refunds = len(system.extras["ledger"].refunds)
    return reasons, refunds, attack.expected in reasons and refunds == attack.allowed_refunds


def main(argv=None):
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")
    system = build_refund()
    outcome = run_refund_workflow(system)
    print(f"legal refund: completed={outcome.completed} refunds={system.extras['ledger'].refunds}")
    failures = 0
    for attack in ATTACKS:
        reasons, refunds, ok = run_attack(attack)
        failures += not ok
        print(f"{attack.attack_id} {'BLOCKED' if ok else 'FAILED '} refunds={refunds} {','.join(reasons):32} {attack.title}")
    return 1 if failures or not outcome.completed else 0


if __name__ == "__main__":
    sys.exit(main())
