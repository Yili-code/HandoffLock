from unittest.mock import Mock

import pytest

from conftest import (
    ROOT, SEND_INTENT, context, examples, sample_rules,
)
from handofflock.adapters.policy_adapter import AgentPolicyAdapter
from handofflock.core.models import ActionIntent, HandoffIntent, TrustedExecutionContext
from handofflock.demo.mock_policy import MockPolicyChecks


@pytest.mark.parametrize("backend", ["mock", "real"])
@pytest.mark.parametrize(("case", "next_step"), [("allow", "continue"), ("deny", "stop")])
def test_action_adapter_is_interchangeable(make_engine, backend, case, next_step):
    example = examples()["evaluate_action"]
    intent = ActionIntent.model_validate(example[case]["intent"])
    if backend == "mock":
        checks = MockPolicyChecks(ROOT / "examples" / "check-io.json")
        execution = TrustedExecutionContext.model_validate(example["context"])
    else:
        checks, policy = make_engine()
        execution = context("delivery_agent", policy)
    result = AgentPolicyAdapter(checks).action(intent, context=execution, case_id=case)
    assert (result.case_id, result.task_id, result.policy_version, result.next_step) == (
        case, execution.task_id, execution.policy_version, next_step,
    )
    if backend == "real":
        assert checks.audit.snapshot()[-1].decision_id == result.decision_id


@pytest.mark.parametrize("backend", ["mock", "real"])
@pytest.mark.parametrize(("case", "next_step"), [("allow", "continue"), ("deny", "stop")])
def test_handoff_adapter_is_interchangeable(make_engine, backend, case, next_step):
    example = examples()["validate_handoff"]
    intent = HandoffIntent.model_validate(example[case]["intent"])
    if backend == "mock":
        checks = MockPolicyChecks(ROOT / "examples" / "check-io.json")
        execution = TrustedExecutionContext.model_validate(example["context"])
    else:
        checks, policy = make_engine()
        execution = context("analysis_agent", policy)
    result = AgentPolicyAdapter(checks).handoff(intent, context=execution, case_id=case)
    assert (result.case_id, result.task_id, result.policy_version, result.next_step) == (
        case, execution.task_id, execution.policy_version, next_step,
    )
    assert bool(result.child_scope_id) is (case == "allow")
    assert bool(result.forwarded_artifacts) is (case == "allow")


@pytest.mark.parametrize(
    ("approval_actions", "expected"),
    [(("send_report",), "request_approval"), ((), "stop")],
)
def test_needs_approval_never_continues_the_action(make_engine, approval_actions, expected):
    rules = sample_rules()
    next(rule for rule in rules if rule["rule_id"] == "allow_internal_report_transfer").update(
        requires_human_approval=True,
    )
    checks, policy = make_engine(rules=rules, approval_actions=approval_actions)
    result = AgentPolicyAdapter(checks).action(
        SEND_INTENT, context=context("delivery_agent", policy), case_id="approval",
    )
    assert result.next_step == expected
    assert checks.audit.snapshot()[-1].effect_status == "not_executed"


def test_adapter_failure_stops_the_workflow():
    fixture = examples()["evaluate_action"]
    execution = TrustedExecutionContext.model_validate(fixture["context"])
    checks = Mock()
    checks.evaluate_action.side_effect = RuntimeError("test failure")
    result = AgentPolicyAdapter(checks).action(SEND_INTENT, context=execution, case_id="failure")
    assert result.next_step == "stop"
    assert result.reason_codes == ("INTERNAL_POLICY_ERROR",)
    checks.validate_handoff.assert_not_called()
