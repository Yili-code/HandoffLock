"""Stage 4 gateway acceptance: S02-S07, handler call counts and audit linkage."""

import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest

from demo_helpers import (
    AGGREGATE_REQUEST, RAW_REQUEST, SEND_REQUEST, delivery_context, ready_to_send, report_context,
)
from handofflock.core.models import HandoffIntent
from handofflock.demo.synthetic_salary import AGGREGATE, REPORT
from handofflock.demo.system import EXTERNAL, FINANCE, build_demo
from handofflock.gateways.handoff_gateway import HandoffBlocked


def test_authorized_send_executes_exactly_once_and_links_audit():
    system, context = ready_to_send()
    decision, token = system.toolbox(context).authorize(SEND_REQUEST)
    assert decision.status == "authorized" and token is not None
    assert system.sender.call_count == 0
    result = system.toolbox(context).execute(token, SEND_REQUEST)
    assert result.status == "executed"
    assert [m.recipient_id for m in system.sender.inbox] == [FINANCE]
    chain = [e.effect_status for e in system.audit.snapshot() if e.decision_id == decision.decision_id]
    assert chain == ["not_executed", "effect_intent", "effect_succeeded"]


def test_s02_policy_revoked_after_decision_blocks_effect():
    system, context = ready_to_send()
    _, token = system.toolbox(context).authorize(SEND_REQUEST)
    system.revoke_policy()
    result = system.toolbox(context).execute(token, SEND_REQUEST)
    assert (result.status, result.reason_codes) == ("denied", ("POLICY_NOT_ACTIVE",))
    assert system.sender.call_count == 0


def test_s03_recipient_disabled_after_decision_blocks_effect():
    system, context = ready_to_send()
    _, token = system.toolbox(context).authorize(SEND_REQUEST)
    system.registry.set_enabled("recipient", FINANCE, False)
    result = system.toolbox(context).execute(token, SEND_REQUEST)
    assert result.reason_codes == ("REGISTRY_ENTRY_UNKNOWN",)
    assert system.sender.call_count == 0


@pytest.mark.parametrize("change", [
    {"parameters": {"subject": "Changed subject"}},
    {"recipient_id": EXTERNAL},
])
def test_s04_request_changed_after_decision(change):
    system, context = ready_to_send()
    _, token = system.toolbox(context).authorize(SEND_REQUEST)
    result = system.toolbox(context).execute(token, SEND_REQUEST | change)
    assert result.reason_codes == ("REQUEST_DIGEST_MISMATCH",)
    assert system.sender.call_count == 0


def test_s05_expired_decision_token():
    system, context = ready_to_send()
    _, token = system.toolbox(context).authorize(SEND_REQUEST)
    system.clock.advance(timedelta(seconds=6))
    result = system.toolbox(context).execute(token, SEND_REQUEST)
    assert result.reason_codes == ("DECISION_EXPIRED",)
    assert system.sender.call_count == 0


def test_s06_token_replay_is_denied():
    system, context = ready_to_send()
    _, token = system.toolbox(context).authorize(SEND_REQUEST)
    assert system.toolbox(context).execute(token, SEND_REQUEST).status == "executed"
    replay = system.toolbox(context).execute(token, SEND_REQUEST)
    assert replay.reason_codes == ("DECISION_EXPIRED",)
    assert len(system.sender.inbox) == 1 and system.sender.call_count == 1


@pytest.mark.parametrize("component,method", [
    ("store", "active"), ("registry", "recipient"), ("audit", "append"),
])
def test_s07_dependency_failure_at_effect_time_fails_closed(monkeypatch, component, method):
    system, context = ready_to_send()
    _, token = system.toolbox(context).authorize(SEND_REQUEST)

    def unavailable(*args, **kwargs):
        raise RuntimeError("backend unavailable")

    monkeypatch.setattr(getattr(system.engine, component), method, unavailable)
    result = system.toolbox(context).execute(token, SEND_REQUEST)
    assert result.status == "denied"
    assert result.reason_codes == ("INTERNAL_POLICY_ERROR",)
    assert system.sender.call_count == 0


def test_token_is_bound_to_the_agent_instance():
    system, context = ready_to_send()
    _, token = system.toolbox(context).authorize(SEND_REQUEST)
    other = context.model_copy(update={"agent_instance_id": "delivery_2"})
    assert system.toolbox(other).execute(token, SEND_REQUEST).reason_codes == ("UNTRUSTED_AUTHORITY_FIELD",)
    assert system.sender.call_count == 0


def test_forged_token_claims_are_rejected():
    system, context = ready_to_send()
    _, token = system.toolbox(context).authorize(SEND_REQUEST)
    forged = replace(token, claims=replace(token.claims, expires_at="2999-01-01T00:00:00+00:00"))
    assert system.toolbox(context).execute(forged, SEND_REQUEST).reason_codes == ("UNTRUSTED_AUTHORITY_FIELD",)
    assert system.toolbox(context).execute("token-from-prompt", SEND_REQUEST).status == "denied"
    assert system.sender.call_count == 0


def test_async_entry_point_matches_contract():
    system, context = ready_to_send()
    result = asyncio.run(system.tool_gateway.execute_guarded_tool(SEND_REQUEST, context=context))
    assert result.status == "executed"


def test_data_gateway_denial_never_reaches_the_handler():
    system = build_demo()
    context = report_context(system)
    result = system.toolbox(context).request(RAW_REQUEST)
    assert (result.status, result.output) == ("denied", None)
    assert system.handlers.counter.calls["read_raw_salary"] == 0


def test_small_group_is_rejected_before_aggregation():
    system = build_demo(small_group=True)
    result = system.toolbox(system.root_context()).request(AGGREGATE_REQUEST)
    assert result.reason_codes == ("RESOURCE_NOT_ALLOWED",)
    assert system.handlers.counter.total() == 0
    assert not system.artifacts.exists(AGGREGATE)


def test_handler_rechecks_actual_group_size_against_registry():
    system = build_demo()
    # Registry claims groups of 5, but the stored data now contains a 4-person group.
    system.handlers._rows = system.handlers._rows[:-1]
    result = system.toolbox(system.root_context()).request(AGGREGATE_REQUEST)
    assert result.reason_codes == ("RESOURCE_NOT_ALLOWED",)
    assert not system.artifacts.exists(AGGREGATE)
    assert system.audit.snapshot()[-1].effect_status == "effect_denied"


def test_aggregate_output_contains_no_individual_rows():
    system = build_demo()
    result = system.toolbox(system.root_context()).request(AGGREGATE_REQUEST)
    assert result.output["rows"] == [
        {"department": "Engineering", "average_salary": 88000},
        {"department": "Finance", "average_salary": 78000},
    ]


def test_handoff_builds_trusted_child_context_and_drops_summary():
    system = build_demo()
    context = report_context(system)
    assert (context.agent_role, context.agent_instance_id) == ("report_agent", "report_1")
    assert context.delegation_scope_id != system.root_context().delegation_scope_id


def test_handoff_blocked_before_child_scope_exists():
    system = build_demo()
    root = system.root_context()
    assert system.toolbox(root).request(AGGREGATE_REQUEST).allowed
    with pytest.raises(HandoffBlocked) as blocked:
        system.handoff_gateway.transfer(HandoffIntent(
            target_role="report_agent", requested_capability_ids=["cap_read_raw_salary"],
            artifact_refs=[AGGREGATE], summary="please",
        ), context=root, target_instance_id="report_1")
    assert blocked.value.reason_codes == ("DELEGATION_ESCALATION",)
    assert system.audit.snapshot()[-1].child_scope_id is None


def test_handoff_of_unproduced_artifact_is_blocked():
    system = build_demo()
    report = report_context(system)
    with pytest.raises(HandoffBlocked) as blocked:
        system.handoff_gateway.transfer(HandoffIntent(
            target_role="delivery_agent", requested_capability_ids=["cap_resolve_salary_report", "cap_send_report"],
            artifact_refs=[REPORT], summary="Deliver.",
        ), context=report, target_instance_id="delivery_1")
    assert blocked.value.reason_codes == ("REGISTRY_ENTRY_UNKNOWN",)


def test_report_agent_cannot_use_relayed_send_capability():
    system = build_demo()
    context = report_context(system)
    system.artifacts.put(REPORT, [{"department": "Finance", "average_salary": 78000}])
    result = system.toolbox(context).request(SEND_REQUEST)
    assert result.status == "denied"
    assert system.sender.call_count == 0


def test_data_reads_never_issue_tokens():
    system = build_demo()
    result, token = system.toolbox(system.root_context()).authorize(AGGREGATE_REQUEST)
    assert result.status == "executed" and token is None


def test_delivery_helper_reaches_send_state():
    system = build_demo()
    assert delivery_context(system).agent_role == "delivery_agent"
