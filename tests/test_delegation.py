from dataclasses import asdict

import pytest
from pydantic import ValidationError

from conftest import (
    AGGREGATE, AGGREGATE_GRANT, HANDOFF_INTENT, REPORT, RESOLVE_GRANT,
    ROLE_GRANTS, context,
)
from handofflock.core.delegation import Capability
from handofflock.core.models import ActionIntent


@pytest.mark.parametrize(
    ("changes", "allowed"),
    [
        ({"allowed_fields": frozenset({"department"})}, True),
        ({"allowed_fields": frozenset({"department", "salary", "employee_id"})}, False),
        ({"min_group_size": 6}, True),
        ({"min_group_size": 4}, False),
        ({"denied_fields": frozenset({"employee_id", "employee_name"})}, True),
        ({"denied_fields": frozenset()}, False),
        ({"requires_approval": True}, True),
        ({"access_mode": "raw_allowed"}, False),
        ({"max_side_effect": "write"}, False),
        ({"group_by_fields": frozenset({"office"})}, False),
    ],
)
def test_typed_capability_subset(changes, allowed):
    candidate = Capability.model_validate(AGGREGATE_GRANT.model_dump() | changes)
    assert candidate.is_subset_of(AGGREGATE_GRANT) is allowed


def test_unknown_constraint_cannot_be_compared():
    with pytest.raises(ValidationError):
        Capability.model_validate(AGGREGATE_GRANT.model_dump() | {"custom_condition": "sometimes"})


@pytest.mark.parametrize(
    "changes",
    [
        {"requested_capability_ids": ["cap_send_report"]},
        {"requested_capability_ids": ["cap_read_raw_salary"]},
        {"requested_capability_ids": ["cap_unknown"]},
        {"requested_capability_ids": []},
        {"artifact_refs": [REPORT]},
        {"target_role": "delivery_agent"},
    ],
)
def test_handoff_rejects_escalation_or_empty_scope(make_engine, changes):
    engine, policy = make_engine()
    result = engine.validate_handoff(
        HANDOFF_INTENT.model_copy(update=changes), context=context("analysis_agent", policy),
    )
    assert result.decision == "deny"
    assert result.reason_codes == ["DELEGATION_ESCALATION"]


def test_child_scope_is_bound_to_role_run_and_policy(make_engine):
    engine, policy = make_engine()
    result = engine.validate_handoff(
        HANDOFF_INTENT.model_copy(update={"summary": "Private source contents"}),
        context=context("analysis_agent", policy),
    )
    assert result.decision == "allow"
    assert result.forwarded_artifacts == [AGGREGATE]
    assert "Private source contents" not in result.sanitized_summary
    event = engine.audit.snapshot()[-1]
    assert event.child_scope_id == result.child_scope_id
    assert "Private source contents" not in str(asdict(event))
    child = context("report_agent", policy, scope_id=result.child_scope_id)
    request = ActionIntent(
        action="resolve_artifact", resource_id=AGGREGATE,
        parameters={"fields": ["department", "average_salary"]},
    )
    assert engine.evaluate_action(request, context=child).decision == "allow"
    for changes in ({"run_id": "run_other"}, {"agent_role": "analysis_agent"}):
        result = engine.evaluate_action(request, context=child.model_copy(update=changes))
        assert result.decision == "deny"


def test_inherited_deny_prevents_handoff(make_engine):
    engine, policy = make_engine(root_denies=(RESOLVE_GRANT,))
    result = engine.validate_handoff(HANDOFF_INTENT, context=context("analysis_agent", policy))
    assert result.decision == "deny"


def test_target_role_needs_active_policy_grant(make_engine):
    from conftest import sample_rules

    rules = [rule for rule in sample_rules() if rule["rule_id"] != "allow_aggregate_artifact_read"]
    engine, policy = make_engine(rules=rules, role_grants=ROLE_GRANTS)
    result = engine.validate_handoff(HANDOFF_INTENT, context=context("analysis_agent", policy))
    assert result.decision == "deny"
    assert result.reason_codes == ["RESOURCE_NOT_ALLOWED"]


def test_handoff_rejects_untrusted_authority_before_creating_scope(make_engine):
    engine, policy = make_engine()
    result = engine.validate_handoff_payload(
        HANDOFF_INTENT.model_dump() | {"from_agent": "trusted_agent"},
        context=context("analysis_agent", policy),
    )
    assert result.reason_codes == ["UNTRUSTED_AUTHORITY_FIELD"]
    assert engine.audit.snapshot()[-1].child_scope_id is None


def test_handoff_does_not_create_scope_when_audit_fails(make_engine, monkeypatch):
    engine, policy = make_engine()

    def unavailable(event):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(engine.audit, "append", unavailable)
    result = engine.validate_handoff(HANDOFF_INTENT, context=context("analysis_agent", policy))
    assert result.reason_codes == ["INTERNAL_POLICY_ERROR"]
    child_context = context("report_agent", policy, scope_id="scope_child_2")
    assert engine.delegation.resolve(child_context, policy) is None
