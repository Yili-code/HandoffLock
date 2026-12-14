"""S4: concurrency, revocation, replay and restarts, across all three ways of running.

``inprocess``   build_demo()
``persistent``  build_demo(state_dir=...)
``http``        build_demo(transport="http", state_dir=...)  (gateways in a child process)
"""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from handofflock.core.models import HandoffIntent
from handofflock.demo.system import FINANCE, build_demo
from handofflock.demo.synthetic_salary import DATASET, REPORT


SEND = {"action": "send_report", "resource_id": REPORT, "tool_id": "tool_simulated_email",
        "recipient_id": FINANCE, "channel": "email", "parameters": {"subject": "summary"}}
AGGREGATE = {"action": "aggregate", "resource_id": DATASET, "tool_id": "tool_salary_aggregate",
             "parameters": {"fields": ["department", "salary"], "group_by": ["department"]}}
THREADS = 16


@pytest.fixture(params=["inprocess", "persistent", "http"])
def system(request, tmp_path):
    options = {"persistent": {"state_dir": tmp_path},
               "http": {"transport": "http", "state_dir": tmp_path}}.get(request.param, {})
    built = build_demo(**options)
    yield built
    built.close()


def delivery_context(system, instance="delivery_1"):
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
    ), context=report, target_instance_id=instance).child_context


def statuses(results):
    return sorted(result.status for result in results)


# ---- replay ---------------------------------------------------------------------------
def test_one_token_raced_by_many_threads_runs_once(system):
    delivery = delivery_context(system)
    toolbox = system.toolbox(delivery)
    _, token = toolbox.authorize(SEND)
    start = threading.Barrier(THREADS)

    def race(_):
        start.wait()
        return toolbox.execute(token, SEND)

    with ThreadPoolExecutor(THREADS) as pool:
        results = list(pool.map(race, range(THREADS)))
    assert statuses(results) == ["denied"] * (THREADS - 1) + ["executed"]
    assert {r.reason_codes for r in results if r.status == "denied"} == {("DECISION_EXPIRED",)}
    assert len(system.sender.inbox) == 1 and system.audit.verify() == []


def test_many_tokens_in_parallel_each_run_once(system):
    delivery = delivery_context(system)
    toolbox = system.toolbox(delivery)
    tokens = [toolbox.authorize(SEND)[1] for _ in range(THREADS)]
    with ThreadPoolExecutor(THREADS) as pool:
        first = list(pool.map(lambda token: toolbox.execute(token, SEND), tokens))
        again = list(pool.map(lambda token: toolbox.execute(token, SEND), tokens))
    assert statuses(first) == ["executed"] * THREADS
    assert statuses(again) == ["denied"] * THREADS
    assert len(system.sender.inbox) == THREADS and system.audit.verify() == []


# ---- revocation and offboarding under load -------------------------------------------
@pytest.mark.parametrize("change", ["revoke", "offboard"])
def test_nothing_is_sent_after_a_change_returns(system, change):
    delivery = delivery_context(system)
    toolbox = system.toolbox(delivery)
    stop = threading.Event()
    sent_before_change_returned = []

    def sender():
        results = []
        while not stop.is_set():
            result = toolbox.request(SEND)
            results.append(result)
            if result.status == "denied":
                break
        return results

    with ThreadPoolExecutor(8) as pool:
        futures = [pool.submit(sender) for _ in range(8)]
        while len(system.sender.inbox) < 8:
            pass
        if change == "revoke":
            system.revoke_policy()
        else:
            system.registry.set_enabled("recipient", FINANCE, False)
        sent_before_change_returned.append(len(system.sender.inbox))
        results = [result for future in futures for result in future.result()]
    stop.set()
    # Every effect happened before the change returned; every later request was denied.
    assert len(system.sender.inbox) == sent_before_change_returned[0]
    expected = "POLICY_NOT_ACTIVE" if change == "revoke" else "RECIPIENT_NOT_ALLOWED"
    denied = [r for r in results if r.status == "denied"]
    assert len(denied) == 8 and all(expected in r.reason_codes or "REGISTRY_ENTRY_UNKNOWN" in r.reason_codes
                                    for r in denied)
    assert toolbox.request(SEND).status == "denied"
    assert system.audit.verify() == []


def test_authorized_before_revocation_is_denied_after(system):
    delivery = delivery_context(system)
    toolbox = system.toolbox(delivery)
    tokens = [toolbox.authorize(SEND)[1] for _ in range(4)]
    system.revoke_policy()
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda token: toolbox.execute(token, SEND), tokens))
    assert statuses(results) == ["denied"] * 4
    assert system.sender.inbox == []


# ---- concurrent handoffs ---------------------------------------------------------------
def test_parallel_handoffs_get_distinct_scopes(system):
    delivery_context(system)  # creates the report artifact once
    root = system.root_context()

    def handoff(index):
        return system.handoff_gateway.transfer(HandoffIntent(
            target_role="report_agent", requested_capability_ids=["cap_resolve_department_aggregate"],
            artifact_refs=["artifact_department_aggregate"], summary="x",
        ), context=root, target_instance_id=f"report_{index}")

    with ThreadPoolExecutor(THREADS) as pool:
        packages = list(pool.map(handoff, range(THREADS)))
    assert len({package.child_scope_id for package in packages}) == THREADS
    assert system.audit.verify() == []


# ---- restarts ---------------------------------------------------------------------------
def test_token_from_before_a_restart_is_useless_after_it(tmp_path):
    first = build_demo(state_dir=tmp_path, run_id="run_restart")
    delivery = delivery_context(first)
    _, token = first.toolbox(delivery).authorize(SEND)
    first.close()
    second = build_demo(state_dir=tmp_path, run_id="run_restart")
    result = second.toolbox(delivery).execute(token, SEND)
    assert result.status == "denied" and second.sender.inbox == []
    assert second.audit.verify() == []
    second.close()


def test_spent_token_stays_spent_across_a_restart_with_the_same_key(tmp_path):
    from handofflock.gateways.tokens import TokenIssuer

    key = b"k" * 32
    first = build_demo(state_dir=tmp_path, run_id="run_restart")
    first.tool_gateway._issuer = TokenIssuer(key=key, nonces=first.tool_gateway.issuer.nonces)
    delivery = delivery_context(first)
    _, token = first.toolbox(delivery).authorize(SEND)
    assert first.toolbox(delivery).execute(token, SEND).status == "executed"
    first.close()
    second = build_demo(state_dir=tmp_path, run_id="run_restart")
    second.tool_gateway._issuer = TokenIssuer(key=key, nonces=second.tool_gateway.issuer.nonces)
    replay = second.toolbox(delivery).execute(token, SEND)
    assert (replay.status, replay.reason_codes) == ("denied", ("DECISION_EXPIRED",))
    second.close()


# ---- two gateway processes on one state file -------------------------------------------
def test_two_gateway_processes_share_revocation_registry_and_audit(tmp_path):
    with build_demo(transport="http", state_dir=tmp_path, run_id="run_shared") as one, \
            build_demo(transport="http", state_dir=tmp_path, run_id="run_shared") as two:
        delivery_one, delivery_two = delivery_context(one, "delivery_one"), delivery_context(two, "delivery_two")
        assert one.toolbox(delivery_one).request(SEND).status == "executed"
        assert two.toolbox(delivery_two).request(SEND).status == "executed"

        one.registry.set_enabled("recipient", FINANCE, False)   # offboarded through process one ...
        assert two.toolbox(delivery_two).request(SEND).status == "denied"   # ... seen by process two
        one.registry.set_enabled("recipient", FINANCE, True)
        assert two.toolbox(delivery_two).request(SEND).status == "executed"

        two.revoke_policy()                                       # revoked through process two ...
        result = one.toolbox(delivery_one).request(SEND)          # ... seen by process one
        assert (result.status, result.reason_codes) == ("denied", ("POLICY_NOT_ACTIVE",))

        # Both processes extended one chain, and each sees the other's events.
        assert one.audit.verify() == [] and two.audit.verify() == []
        assert len(one.audit.snapshot()) == len(two.audit.snapshot())
