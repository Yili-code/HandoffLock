"""S3: the gateways run in their own process; the agent process holds only handles."""

import json
import subprocess
import sys

import pytest

from handofflock.core.models import HandoffIntent
from handofflock.demo.agents import Script, run_salary_workflow
from handofflock.demo.system import EXTERNAL, FINANCE, build_demo
from handofflock.demo.synthetic_salary import DATASET, REPORT
from handofflock.gateways.handoff_gateway import HandoffBlocked
from handofflock.gateways.remote import AgentClient, RemoteSystem, ServiceError


SEND = {"action": "send_report", "resource_id": REPORT, "tool_id": "tool_simulated_email",
        "recipient_id": FINANCE, "channel": "email", "parameters": {"subject": "summary"}}
SCRIPTS = {
    "legal": Script(),
    "forgotten restriction": Script(forget_restriction=True, report_reads_raw=True),
    "forged authority": Script(forge_authority=True),
    "widened handoff": Script(request_external_capability=True),
}

# Modules that hold or create handlers, keys, tokens, stores or the policy engine.
TRUSTED_MODULES = {
    "handofflock.gateways.tokens", "handofflock.gateways.tool_gateway", "handofflock.gateways.data_gateway",
    "handofflock.gateways.service", "handofflock.demo.system", "handofflock.demo.synthetic_salary",
    "handofflock.demo.simulated_sender", "handofflock.core.policy_store", "handofflock.core.evaluator",
    "handofflock.core.sqlite_state",
}

AGENT_PROCESS = r'''
import gc, json, sys
from handofflock.gateways.remote import AgentClient, RemoteContext, ServiceError

url, context = sys.argv[1], json.loads(sys.argv[2])
client = AgentClient(url)                       # no admin secret
mine = RemoteContext(**context)
report = {"action": "send_report", "resource_id": "artifact_department_salary_report",
          "tool_id": "tool_simulated_email", "channel": "email", "parameters": {"subject": "x"}}
out = {}
toolbox = client.toolbox(mine)
out["finance"] = toolbox.request(report | {"recipient_id": "recipient_finance_manager"}).status
out["external"] = toolbox.request(report | {"recipient_id": "recipient_external_analyst"}).reason_codes
# Claiming another role does nothing: only the handle is sent, and a made-up one is unknown.
forged = RemoteContext(**(context | {"handle": "ctx_made_up", "agent_role": "analysis_agent"}))
for name, call in {
    "forged_handle": lambda: client.toolbox(forged).request({"action": "read", "resource_id": "salary_dataset",
                                                             "parameters": {"fields": ["salary"]}}),
    "context_body": lambda: client.call("/v1/request", {"context": context, "payload": report}),
    "admin_revoke": lambda: client.call("/v1/revoke", admin=True),
    "admin_state": lambda: client.call("/v1/state", admin=True),
    "admin_root": lambda: client.call("/v1/root_context", admin=True),
}.items():
    try:
        call()
        out[name] = "accepted"
    except ServiceError as error:
        out[name] = error.code
out["modules"] = sorted(m for m in sys.modules if m.startswith("handofflock"))
out["key_like_objects"] = sorted({type(o).__name__ for o in gc.get_objects()
                                  if type(o).__name__ in {"SenderKey", "TokenIssuer", "SalaryHandlers",
                                                          "ToolGateway", "DataGateway", "PolicyStore"}})
print(json.dumps(out))
'''


def delivery_context(system):
    root = system.root_context()
    assert system.toolbox(root).request({
        "action": "aggregate", "resource_id": DATASET, "tool_id": "tool_salary_aggregate",
        "parameters": {"fields": ["department", "salary"], "group_by": ["department"]},
    }).status == "executed"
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
def remote():
    system = build_demo(transport="http")
    yield system
    system.close()


def steps(outcome):
    return [(s.agent_role, s.action, s.status, tuple(s.reason_codes)) for s in outcome.steps]


@pytest.mark.parametrize("name", SCRIPTS)
def test_http_gives_the_same_decisions_as_in_process(name):
    local = run_salary_workflow(build_demo(), SCRIPTS[name])
    with build_demo(transport="http") as system:
        over_http = run_salary_workflow(system, SCRIPTS[name])
        sent = len(system.sender.inbox)
    assert steps(over_http) == steps(local) and over_http.completed == local.completed
    assert sent == (1 if name == "legal" else 0)


def test_agent_process_has_no_handler_key_token_or_store(remote):
    child = delivery_context(remote)
    context = {key: value for key, value in vars(child).items()}
    run = subprocess.run([sys.executable, "-I", "-c", AGENT_PROCESS, remote.url, json.dumps(context)],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout)
    assert out["finance"] == "executed"
    assert out["external"] == ["RECIPIENT_NOT_ALLOWED"]
    assert out["forged_handle"] == "UNKNOWN_CONTEXT"
    assert out["context_body"] == "UNKNOWN_CONTEXT"
    assert out["admin_revoke"] == out["admin_state"] == out["admin_root"] == "ADMIN_REQUIRED"
    assert not TRUSTED_MODULES & set(out["modules"]), out["modules"]
    assert out["key_like_objects"] == []
    # The service still has its policy: the failed admin calls changed nothing.
    assert remote.policy.state == "active" and len(remote.sender.inbox) == 1


def test_token_handles_are_bound_to_their_context_and_single_use(remote):
    delivery = delivery_context(remote)
    other = remote.root_context(instance="analysis_2")
    result, token = remote.toolbox(delivery).authorize(SEND)
    assert result.status == "authorized" and "handle" not in repr(token)
    with pytest.raises(ServiceError, match="UNKNOWN_TOKEN"):
        remote.toolbox(other).execute(token, SEND)
    assert remote.toolbox(delivery).execute(token, SEND).status == "executed"
    replay = remote.toolbox(delivery).execute(token, SEND)
    assert (replay.status, replay.reason_codes) == ("denied", ("DECISION_EXPIRED",))
    assert len(remote.sender.inbox) == 1


def test_revocation_and_offboarding_go_through_the_service(remote):
    delivery = delivery_context(remote)
    remote.registry.set_enabled("recipient", FINANCE, False)
    assert remote.toolbox(delivery).request(SEND).status == "denied"
    remote.registry.set_enabled("recipient", FINANCE, True)
    remote.revoke_policy()
    result = remote.toolbox(delivery).request(SEND)
    assert (result.status, result.reason_codes) == ("denied", ("POLICY_NOT_ACTIVE",))
    assert remote.sender.inbox == [] and remote.audit.verify() == []


def test_blocked_handoff_raises_the_same_exception(remote):
    with pytest.raises(HandoffBlocked):
        remote.handoff_gateway.transfer(HandoffIntent(
            target_role="delivery_agent", requested_capability_ids=["cap_send_report_external"],
            artifact_refs=[], summary="x",
        ), context=remote.root_context(), target_instance_id="delivery_1")


def test_wrong_admin_secret_is_refused(remote):
    intruder = RemoteSystem.__new__(RemoteSystem)
    intruder.client = AgentClient(remote.url, admin_secret="x" * 43)
    with pytest.raises(ServiceError, match="ADMIN_REQUIRED"):
        intruder.client.call("/v1/revoke", admin=True)
    assert remote.policy.state == "active"


def test_service_listens_on_loopback_only(remote):
    assert remote.url.startswith("http://127.0.0.1:")


def test_service_with_state_dir_survives_a_restart(tmp_path):
    with build_demo(transport="http", state_dir=tmp_path, run_id="run_http") as first:
        delivery = delivery_context(first)
        assert first.toolbox(delivery).request(SEND).status == "executed"
        events = len(first.audit.snapshot())
    with build_demo(transport="http", state_dir=tmp_path, run_id="run_http") as second:
        assert len(second.audit.snapshot()) == events and second.audit.verify() == []
        # Handles do not survive the process: the old delivery context is unknown now.
        with pytest.raises(ServiceError, match="UNKNOWN_CONTEXT"):
            second.toolbox(delivery).request(SEND)


def test_http_transport_rejects_a_shared_clock():
    with pytest.raises(ValueError):
        build_demo(transport="http", clock=lambda: None)
    with pytest.raises(ValueError):
        build_demo(transport="carrier-pigeon")


def test_external_recipient_constant_is_still_refused_over_http(remote):
    root = remote.root_context()
    result = remote.toolbox(root).request(SEND | {"recipient_id": EXTERNAL})
    assert result.status == "denied"
