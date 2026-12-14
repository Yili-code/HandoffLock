"""S2: no policy or registry change can land between the recheck and the effect."""

import threading

import pytest

from handofflock.core.barrier import EffectBarrier
from handofflock.demo.system import FINANCE, build_demo
from handofflock.demo.synthetic_salary import DATASET, REPORT
from handofflock.gateways.tool_gateway import ToolGateway


SEND = {"action": "send_report", "resource_id": REPORT, "tool_id": "tool_simulated_email",
        "recipient_id": FINANCE, "channel": "email", "parameters": {"subject": "summary"}}
AGGREGATE = {"action": "aggregate", "resource_id": DATASET, "tool_id": "tool_salary_aggregate",
             "parameters": {"fields": ["department", "salary"], "group_by": ["department"]}}
WAIT = 2.0


def delivery_context(system):
    """Run the legal flow up to the delivery agent and return its context."""
    from handofflock.core.models import HandoffIntent

    root = system.root_context()
    assert system.toolbox(root).request(AGGREGATE).status == "executed"
    report = system.handoff_gateway.transfer(HandoffIntent(
        target_role="report_agent", requested_capability_ids=[
            "cap_resolve_department_aggregate", "cap_resolve_salary_report", "cap_send_report"],
        artifact_refs=["artifact_department_aggregate"], summary="write",
    ), context=root, target_instance_id="report_1").child_context
    system.artifacts.put(REPORT, [{"department": "Sales", "average_salary": 1}])
    return system.handoff_gateway.transfer(HandoffIntent(
        target_role="delivery_agent", requested_capability_ids=["cap_resolve_salary_report", "cap_send_report"],
        artifact_refs=[REPORT], summary="send",
    ), context=report, target_instance_id="delivery_1").child_context


@pytest.fixture
def system():
    return build_demo()


def pause_after_recheck(system, monkeypatch):
    """Make the gateway stop right after its final recheck until ``go`` is set."""
    reached, go = threading.Event(), threading.Event()
    engine = system.tool_gateway._engine
    original = engine.evaluate_payload

    def evaluate(payload, *, context):
        decision = original(payload, context=context)
        if threading.current_thread().name == "effect" and not reached.is_set():
            reached.set()  # this was the gateway's final recheck
            go.wait(WAIT)
        return decision

    monkeypatch.setattr(engine, "evaluate_payload", evaluate)
    return reached, go


@pytest.mark.parametrize("change", ["revoke", "offboard"])
def test_change_during_the_window_waits_for_the_effect(system, monkeypatch, change):
    context = delivery_context(system)
    result, token = system.tool_gateway.authorize(SEND, context=context)
    assert token is not None
    reached, go = pause_after_recheck(system, monkeypatch)
    outcome = {}
    effect = threading.Thread(name="effect", target=lambda: outcome.setdefault(
        "first", system.tool_gateway.execute(token, SEND, context=context)))
    effect.start()
    assert reached.wait(WAIT)

    def apply():
        if change == "revoke":
            system.revoke_policy()
        else:
            system.registry.set_enabled("recipient", FINANCE, False)

    changer = threading.Thread(target=apply)
    changer.start()
    changer.join(0.2)
    assert changer.is_alive(), "the change landed between the recheck and the effect"
    go.set()
    effect.join(WAIT)
    changer.join(WAIT)
    assert not changer.is_alive()
    # The effect decided before the change ran; it happened before the change returned.
    assert outcome["first"].status == "executed"
    assert len(system.sender.inbox) == 1
    # Anything after the change is denied.
    assert system.tool_gateway.run(SEND, context=context).status == "denied"


def test_change_before_the_recheck_is_seen(system):
    context = delivery_context(system)
    _, token = system.tool_gateway.authorize(SEND, context=context)
    system.registry.set_enabled("recipient", FINANCE, False)
    result = system.tool_gateway.execute(token, SEND, context=context)
    assert result.status == "denied" and system.sender.inbox == []


def test_without_the_barrier_the_window_is_open(system, monkeypatch):
    """Control: the same interleaving with a private barrier sends after revocation."""
    context = delivery_context(system)
    gateway = system.tool_gateway
    gateway._barrier = EffectBarrier()  # no longer shared with the store and registry
    _, token = gateway.authorize(SEND, context=context)
    reached, go = pause_after_recheck(system, monkeypatch)
    outcome = {}
    effect = threading.Thread(name="effect", target=lambda: outcome.setdefault(
        "first", gateway.execute(token, SEND, context=context)))
    effect.start()
    assert reached.wait(WAIT)
    system.revoke_policy()  # returns at once
    assert system.store.get(system.policy.policy_id, system.policy.version)[0].state == "revoked"
    go.set()
    effect.join(WAIT)
    assert outcome["first"].status == "executed"  # an effect after the revoke returned


def test_waiting_change_is_not_starved_by_new_effects():
    barrier = EffectBarrier()
    order, inside, release = [], threading.Event(), threading.Event()

    def long_effect():
        with barrier.shared():
            inside.set()
            release.wait(WAIT)
            order.append("effect 1")

    def change():
        with barrier.exclusive():
            order.append("change")

    def late_effect():
        with barrier.shared():
            order.append("effect 2")

    first = threading.Thread(target=long_effect)
    first.start()
    inside.wait(WAIT)
    writer = threading.Thread(target=change)
    writer.start()
    while not barrier._writers_waiting:
        pass
    late = threading.Thread(target=late_effect)
    late.start()
    release.set()
    for thread in (first, writer, late):
        thread.join(WAIT)
    assert order == ["effect 1", "change", "effect 2"]


def test_a_handler_cannot_change_policy_from_inside_an_effect():
    barrier = EffectBarrier()
    with barrier.shared(), barrier.shared():  # nested shared does not wait
        with pytest.raises(RuntimeError):
            with barrier.exclusive():
                pass


def test_default_gateway_still_has_a_barrier(system):
    gateway = ToolGateway(engine=system.engine, handlers={})
    assert isinstance(gateway._barrier, EffectBarrier)
