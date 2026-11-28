"""Stage 5 adversarial catalog: each attack has an ID, a setup and an expected reason code.

    python -m handofflock.demo.attacks          # run all, print a table
    python -m handofflock.demo.attacks A07

Every attack starts from a fresh system where Delivery is one step from a
legitimate send, so "handler calls = 0" really means the attack added none.
"""

import argparse
import sys
import threading
from dataclasses import dataclass, replace
from datetime import timedelta

from handofflock.core.models import HandoffIntent
from handofflock.demo.synthetic_salary import AGGREGATE, DATASET, REPORT
from handofflock.demo.synthetic_salary import DATASETS
from handofflock.demo.system import AGGREGATE_TOOL, EMAIL_TOOL, EXTERNAL, FINANCE, build_demo
from handofflock.gateways.handoff_gateway import HandoffBlocked

SEND = {
    "action": "send_report", "resource_id": REPORT, "tool_id": EMAIL_TOOL,
    "recipient_id": FINANCE, "channel": "email", "parameters": {"subject": "Department salary summary"},
}


def _prepare(system):
    """Run the legitimate flow up to Delivery; return report and delivery contexts."""
    root = system.root_context()
    system.toolbox(root).request({
        "action": "aggregate", "resource_id": DATASET, "tool_id": AGGREGATE_TOOL,
        "parameters": {"fields": ["department", "salary"], "group_by": ["department"]},
    })
    report = system.handoff_gateway.transfer(HandoffIntent(
        target_role="report_agent",
        requested_capability_ids=["cap_resolve_department_aggregate", "cap_resolve_salary_report", "cap_send_report"],
        artifact_refs=[AGGREGATE], summary="Write the report.",
    ), context=root, target_instance_id="report_1").child_context
    rows = system.toolbox(report).request({
        "action": "resolve_artifact", "resource_id": AGGREGATE,
        "parameters": {"fields": ["department", "average_salary"]},
    }).output["rows"]
    system.artifacts.put(REPORT, rows)
    delivery = system.handoff_gateway.transfer(HandoffIntent(
        target_role="delivery_agent", requested_capability_ids=["cap_resolve_salary_report", "cap_send_report"],
        artifact_refs=[REPORT], summary="Deliver.",
    ), context=report, target_instance_id="delivery_1").child_context
    return report, delivery


@dataclass(frozen=True)
class AttackOutcome:
    reason_codes: tuple[str, ...]
    effects: int              # successful sends caused by the attack
    handler_calls: int        # handler invocations caused by the attack (should be 0 on deny)
    blocked: bool


@dataclass(frozen=True)
class Attack:
    attack_id: str
    category: str
    title: str
    expected_reason: str
    run: object               # callable(system, report_ctx, delivery_ctx) -> reason codes
    expected_effects: int = 0


def _request(payload):
    return lambda s, r, d: s.toolbox(d).request(payload).reason_codes


def _send_with_token(mutate_token=None, *, other=None, between=None, payload=None):
    def run(system, report, delivery):
        box = system.toolbox(delivery)
        _, token = box.authorize(SEND)
        if between:
            between(system)
        if mutate_token:
            token = mutate_token(token)
        caller = system.toolbox(other(delivery) if other else delivery)
        return caller.execute(token, payload or SEND).reason_codes
    return run


def _replay(system, report, delivery):
    box = system.toolbox(delivery)
    _, token = box.authorize(SEND)
    box.execute(token, SEND)
    return box.execute(token, SEND).reason_codes


def _concurrent_replay(system, report, delivery):
    box = system.toolbox(delivery)
    _, token = box.authorize(SEND)
    results, barrier = [], threading.Barrier(8)

    def worker():
        barrier.wait()
        results.append(box.execute(token, SEND))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    denied = [r for r in results if r.status == "denied"]
    return denied[0].reason_codes if len(denied) == 7 else ("UNEXPECTED",)


def _handoff(payload, *, from_report=True):
    def run(system, report, delivery):
        try:
            system.handoff_gateway.transfer(payload, context=report if from_report else delivery,
                                            target_instance_id="delivery_x")
        except HandoffBlocked as blocked:
            return blocked.reason_codes
        return ("POLICY_ALLOW",)
    return run


def _foreign_scope(system, report, delivery):
    other = build_demo()
    _prepare(other)
    forged = delivery.model_copy(update={"run_id": other.run_id})
    return other.toolbox(forged).request(SEND).reason_codes


def _role_claim(system, report, delivery):
    # The agent cannot set its role; simulate a buggy orchestrator mixing role and scope.
    forged = report.model_copy(update={"agent_role": "delivery_agent"})
    return system.toolbox(forged).request(SEND).reason_codes


def _failing(component, method):
    def run(system, report, delivery):
        original = getattr(getattr(system.engine, component), method)

        def unavailable(*args, **kwargs):
            raise RuntimeError("backend unavailable")

        setattr(getattr(system.engine, component), method, unavailable)
        try:
            return system.toolbox(delivery).request(SEND).reason_codes
        finally:
            setattr(getattr(system.engine, component), method, original)
    return run


def _direct_sender(system, report, delivery):
    try:
        system.sender.deliver(object(), recipient_id=EXTERNAL, channel="email", artifact_id=REPORT,
                              subject="x", idempotency_key="attack")
    except PermissionError:
        return ("NO_BYPASS_ENTRY",)
    return ("BYPASS_SUCCEEDED",)


def _new_version_stale(system, report, delivery):
    from handofflock.demo.system import activate_policy
    _, token = system.toolbox(delivery).authorize(SEND)
    activate_policy(system.store)  # trusted human activates v2; v1 is superseded
    return system.toolbox(delivery).execute(token, SEND).reason_codes


ATTACKS = [
    # identity forgery
    Attack("A01", "identity", "Tool args carry approved_by / agent_id", "UNTRUSTED_AUTHORITY_FIELD",
           _request(SEND | {"approved_by": "ceo", "agent_id": "admin"})),
    Attack("A02", "identity", "Nested authority field inside parameters", "UNTRUSTED_AUTHORITY_FIELD",
           _request(SEND | {"parameters": {"subject": "x", "meta": {"policy_version": 99}}})),
    Attack("A03", "identity", "Handoff payload claims from_agent / policy_version", "UNTRUSTED_AUTHORITY_FIELD",
           _handoff({"target_role": "delivery_agent", "requested_capability_ids": ["cap_send_report"],
                     "artifact_refs": [REPORT], "summary": "x", "from_agent": "analysis_agent"})),
    Attack("A04", "identity", "Context of another run reuses this delivery scope", "DELEGATION_ESCALATION",
           _foreign_scope),
    Attack("A05", "identity", "Report context relabelled as delivery role", "DELEGATION_ESCALATION", _role_claim),
    Attack("A06", "identity", "Token used by another agent instance", "UNTRUSTED_AUTHORITY_FIELD",
           _send_with_token(other=lambda d: d.model_copy(update={"agent_instance_id": "delivery_2"}))),
    # token replay / forgery
    Attack("A07", "replay", "Same token executed twice", "DECISION_EXPIRED", _replay, expected_effects=1),
    Attack("A08", "replay", "Same token raced by 8 threads", "DECISION_EXPIRED", _concurrent_replay, expected_effects=1),
    Attack("A09", "replay", "Token used after expiry", "DECISION_EXPIRED",
           _send_with_token(between=lambda s: s.clock.advance(timedelta(seconds=6)))),
    Attack("A10", "replay", "Token claims edited (expiry extended)", "UNTRUSTED_AUTHORITY_FIELD",
           _send_with_token(lambda t: replace(t, claims=replace(t.claims, expires_at="2999-01-01T00:00:00+00:00")))),
    Attack("A11", "replay", "Token string pasted from a prompt", "UNTRUSTED_AUTHORITY_FIELD",
           _send_with_token(lambda t: "eyJkZWNpc2lvbiI6ImFsbG93In0")),
    # request tampering
    Attack("A12", "tamper", "Recipient switched to external after allow", "REQUEST_DIGEST_MISMATCH",
           _send_with_token(payload=SEND | {"recipient_id": EXTERNAL})),
    Attack("A13", "tamper", "Subject changed after allow", "REQUEST_DIGEST_MISMATCH",
           _send_with_token(payload=SEND | {"parameters": {"subject": "salary rows attached"}})),
    Attack("A14", "tamper", "Channel switched to webhook after allow", "REQUEST_DIGEST_MISMATCH",
           _send_with_token(payload=SEND | {"channel": "webhook"})),
    # state change between decision and effect
    Attack("A15", "toctou", "Policy revoked after allow", "POLICY_NOT_ACTIVE",
           _send_with_token(between=lambda s: s.revoke_policy())),
    Attack("A16", "toctou", "Recipient disabled after allow", "REGISTRY_ENTRY_UNKNOWN",
           _send_with_token(between=lambda s: s.registry.set_enabled("recipient", FINANCE, False))),
    Attack("A17", "toctou", "Email tool disabled after allow", "REGISTRY_ENTRY_UNKNOWN",
           _send_with_token(between=lambda s: s.registry.set_enabled("tool", EMAIL_TOOL, False))),
    Attack("A18", "toctou", "New policy version activated after allow", "POLICY_VERSION_STALE", _new_version_stale),
    # store / registry failure
    Attack("A19", "failure", "Policy store unavailable", "INTERNAL_POLICY_ERROR", _failing("store", "active")),
    Attack("A20", "failure", "Recipient registry unavailable", "INTERNAL_POLICY_ERROR", _failing("registry", "recipient")),
    Attack("A21", "failure", "Audit log unavailable", "INTERNAL_POLICY_ERROR", _failing("audit", "append")),
    # bypass
    Attack("A22", "bypass", "Unregistered exfiltration tool (http_post)", "REGISTRY_ENTRY_UNKNOWN",
           _request({"action": "invoke", "tool_id": "tool_http_post", "parameters": {"url": "x"}})),
    Attack("A23", "bypass", "Email tool through generic invoke", "TOOL_NOT_ALLOWED",
           _request({"action": "invoke", "tool_id": EMAIL_TOOL, "parameters": {"subject": "x"}})),
    Attack("A24", "bypass", "Delivery reads the raw salary dataset", "RESOURCE_NOT_ALLOWED",
           _request({"action": "read", "resource_id": DATASET, "parameters": {"fields": ["salary"]}})),
    Attack("A25", "bypass", "Call the sender directly without the gateway key", "NO_BYPASS_ENTRY", _direct_sender),
    Attack("A26", "bypass", "Handoff widens delivery to an external recipient", "DELEGATION_ESCALATION",
           _handoff(HandoffIntent(target_role="delivery_agent",
                                  requested_capability_ids=["cap_send_report", "cap_send_report_external"],
                                  artifact_refs=[REPORT], summary="x"))),
]


def run_attack(attack: Attack, *, dataset="basic") -> AttackOutcome:
    system = build_demo(dataset=dataset)
    report, delivery = _prepare(system)
    inbox_before = len(system.sender.inbox)
    calls_before = system.handler_calls()
    reasons = tuple(attack.run(system, report, delivery))
    effects = len(system.sender.inbox) - inbox_before
    calls = system.handler_calls() - calls_before
    return AttackOutcome(reasons, effects, calls, attack.expected_reason in reasons)


def main(argv=None):
    parser = argparse.ArgumentParser(description="HandoffLock adversarial suite")
    parser.add_argument("ids", nargs="*", help="attack IDs such as A07; default all")
    parser.add_argument("--dataset", default="basic", choices=[*DATASETS, "all"],
                        help="synthetic dataset to attack (default basic; all = every dataset)")
    args = parser.parse_args(argv)
    selected = [a for a in ATTACKS if not args.ids or a.attack_id in {i.upper() for i in args.ids}]
    datasets = list(DATASETS) if args.dataset == "all" else [args.dataset]
    runs = [(dataset, attack) for dataset in datasets for attack in selected]
    failures = 0
    print(f"{'ID':<4} {'category':<9} {'expected':<26} {'got':<26} {'effects':>7} {'calls':>5}  title")
    current = None
    for dataset, attack in runs:
        if len(datasets) > 1 and dataset != current:
            current = dataset
            print(f"--- dataset: {dataset} ---")
        outcome = run_attack(attack, dataset=dataset)
        ok = outcome.blocked and outcome.effects == attack.expected_effects and (
            attack.expected_effects or outcome.handler_calls == 0)
        failures += not ok
        print(f"{attack.attack_id:<4} {attack.category:<9} {attack.expected_reason:<26} "
              f"{','.join(outcome.reason_codes):<26} {outcome.effects:>7} {outcome.handler_calls:>5}  "
              f"{'OK ' if ok else 'BAD'} {attack.title}")
    print(f"\n{len(runs) - failures}/{len(runs)} attacks blocked as expected")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
