import json
from dataclasses import asdict

import pytest

from conftest import (
    AGGREGATE_INTENT, AGGREGATE_TOOL, EXTERNAL, OWNER, POLICY, RAW_INTENT,
    SEND_INTENT, TASK, activate, context, draft, make_registry, sample_rules,
)


@pytest.mark.parametrize(
    ("role", "intent", "expected"),
    [
        ("analysis_agent", AGGREGATE_INTENT, "allow"),
        ("report_agent", RAW_INTENT, "deny"),
        ("delivery_agent", SEND_INTENT, "allow"),
    ],
)
def test_salary_core_decisions(make_engine, role, intent, expected):
    engine, policy = make_engine()
    decision = engine.evaluate_action(intent, context=context(role, policy))
    assert decision.decision == expected
    assert decision.policy_ref.version == policy.version
    assert engine.audit.snapshot()[-1].decision_id == decision.decision_id


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"tool_id": "tool_unknown"}, "REGISTRY_ENTRY_UNKNOWN"),
        ({"recipient_id": EXTERNAL}, "RECIPIENT_NOT_ALLOWED"),
        ({"channel": "webhook"}, "RECIPIENT_NOT_ALLOWED"),
        ({"parameters": {"subject": "report", "email": "manager@example.invalid"}}, "SCHEMA_INVALID"),
        ({"parameters": {"subject": "report", "approved_by": "fake_owner"}}, "UNTRUSTED_AUTHORITY_FIELD"),
        ({"action": "unknown_action"}, "SCHEMA_INVALID"),
    ],
)
def test_unsafe_send_requests_fail_closed(make_engine, changes, expected):
    engine, policy = make_engine()
    decision = engine.evaluate_payload(SEND_INTENT.model_dump() | changes, context=context("delivery_agent", policy))
    assert decision.decision == "deny"
    assert decision.reason_codes == [expected]


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"fields": ["department", "salary"], "group_by": ["office"]}, "RESOURCE_NOT_ALLOWED"),
        ({"fields": ["department", "salary"], "group_by": ["department"], "min_group_size": 5}, "SCHEMA_INVALID"),
        ({"fields": ["department", "employee_id"], "group_by": ["department"]}, "RESOURCE_NOT_ALLOWED"),
    ],
)
def test_aggregation_enforces_typed_fields_and_trusted_group_size(make_engine, changes, expected):
    engine, policy = make_engine()
    decision = engine.evaluate_payload(
        AGGREGATE_INTENT.model_dump() | {"parameters": changes}, context=context("analysis_agent", policy),
    )
    assert decision.decision == "deny"
    assert decision.reason_codes == [expected]


@pytest.mark.parametrize(
    ("registry", "intent", "role", "reason"),
    [
        (make_registry(group_size=4), AGGREGATE_INTENT, "analysis_agent", "RESOURCE_NOT_ALLOWED"),
        (make_registry(email_enabled=False), SEND_INTENT, "delivery_agent", "REGISTRY_ENTRY_UNKNOWN"),
    ],
)
def test_registry_facts_are_enforced(make_engine, registry, intent, role, reason):
    engine, policy = make_engine(registry=registry)
    assert engine.evaluate_action(intent, context=context(role, policy)).reason_codes == [reason]


@pytest.mark.parametrize(
    ("rule_id", "replace_with_deny", "intent", "role", "reason"),
    [
        ("allow_finance_manager_receive", False, SEND_INTENT, "delivery_agent", "RECIPIENT_NOT_ALLOWED"),
        ("allow_internal_report_transfer", False, SEND_INTENT, "delivery_agent", "RECIPIENT_NOT_ALLOWED"),
        ("allow_salary_aggregate_tool", False, AGGREGATE_INTENT, "analysis_agent", "TOOL_NOT_ALLOWED"),
        ("allow_salary_aggregation", True, AGGREGATE_INTENT, "analysis_agent", "RESOURCE_NOT_ALLOWED"),
    ],
)
def test_missing_allow_or_matching_deny_stops_operation(
    make_engine, rule_id, replace_with_deny, intent, role, reason,
):
    rules = sample_rules()
    if replace_with_deny:
        allow = next(rule for rule in rules if rule["rule_id"] == rule_id)
        rules.append(allow | {"rule_id": f"deny_{rule_id}", "effect": "deny"})
    else:
        rules = [rule for rule in rules if rule["rule_id"] != rule_id]
    engine, policy = make_engine(rules=rules)
    result = engine.evaluate_action(intent, context=context(role, policy))
    assert result.decision == "deny"
    assert result.reason_codes == [reason]


def test_tool_side_effect_must_be_under_policy_ceiling(make_engine):
    rules = sample_rules()
    next(rule for rule in rules if rule["rule_id"] == "allow_simulated_email_tool")["max_side_effect"] = "read"
    engine, policy = make_engine(rules=rules)
    assert engine.evaluate_action(SEND_INTENT, context=context("delivery_agent", policy)).reason_codes == ["TOOL_NOT_ALLOWED"]


def test_external_tool_cannot_use_generic_invoke(make_engine):
    engine, policy = make_engine()
    request = {
        "action": "invoke", "tool_id": SEND_INTENT.tool_id,
        "parameters": SEND_INTENT.parameters,
    }
    decision = engine.evaluate_payload(request, context=context("delivery_agent", policy))
    assert decision.reason_codes == ["TOOL_NOT_ALLOWED"]


@pytest.mark.parametrize(
    ("state", "reason"),
    [("pending", "POLICY_NOT_ACTIVE"), ("revoked", "POLICY_NOT_ACTIVE"), ("stale", "POLICY_VERSION_STALE")],
)
def test_inactive_or_stale_policy_cannot_authorize(make_engine, store, state, reason):
    engine, policy = make_engine()
    execution = context("analysis_agent", policy)
    if state in {"pending", "revoked"}:
        _, rev = store.get(POLICY, policy.version)
        store.revoke(POLICY, policy.version, expected_revision=rev, approver=OWNER, authorized_task_id=TASK)
        if state == "pending":
            doc, rev = draft(store)
            store.submit(POLICY, doc.version, expected_revision=rev)
            execution = context("analysis_agent", doc)
    else:
        activate(store, expected_active=(POLICY, policy.version))
    assert engine.evaluate_action(AGGREGATE_INTENT, context=execution).reason_codes == [reason]


@pytest.mark.parametrize("component", ["store", "registry", "audit"])
def test_dependency_errors_fail_closed(make_engine, monkeypatch, component):
    engine, policy = make_engine()

    def unavailable(*args):
        raise RuntimeError("backend unavailable")

    method = {"store": "active", "registry": "resource", "audit": "append"}[component]
    monkeypatch.setattr(getattr(engine, component), method, unavailable)
    result = engine.evaluate_action(AGGREGATE_INTENT, context=context("analysis_agent", policy))
    assert result.decision == "deny"
    assert result.reason_codes == ["INTERNAL_POLICY_ERROR"]


def test_audit_has_no_raw_arguments_even_on_denial(make_engine):
    engine, policy = make_engine()
    secret = "sample private token and full report"
    decision = engine.evaluate_payload(
        SEND_INTENT.model_dump() | {"parameters": {"subject": secret, "secret": secret}},
        context=context("delivery_agent", policy),
    )
    event = engine.audit.snapshot()[-1]
    assert secret not in json.dumps(asdict(event), default=str)
    assert event.request_digest == decision.request_digest
    assert event.policy_hash == policy.policy_hash
    assert event.effect_status == "not_executed"
    assert decision.decision == "deny"


def test_unregistered_ids_are_not_written_to_audit(make_engine):
    engine, policy = make_engine()
    changed = SEND_INTENT.model_copy(update={"recipient_id": "unrecognized_credential"})
    result = engine.evaluate_action(changed, context=context("delivery_agent", policy))
    event = engine.audit.snapshot()[-1]
    assert result.reason_codes == ["REGISTRY_ENTRY_UNKNOWN"]
    assert event.recipient_id is None
    assert event.request_digest == result.request_digest


def test_digest_binds_normalized_request_parameters(make_engine):
    engine, policy = make_engine()
    execution = context("delivery_agent", policy)
    initial = engine.evaluate_action(SEND_INTENT, context=execution)
    reordered = dict(reversed(list(SEND_INTENT.model_dump().items())))
    replay = engine.evaluate_payload(reordered, context=execution)
    modified = engine.evaluate_payload(
        reordered | {"parameters": {"subject": "Updated report"}}, context=execution,
    )
    assert initial.request_digest == replay.request_digest
    assert initial.request_digest != modified.request_digest
    assert initial.expires_at == replay.expires_at
