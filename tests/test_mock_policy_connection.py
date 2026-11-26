import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic import TypeAdapter

from handofflock.core.models import (
    ActionIntent,
    HandoffDecision,
    HandoffIntent,
    PolicyChecks,
    PolicyDecision,
    TrustedExecutionContext,
)
from handofflock.demo.mock_policy import MockPolicyChecks


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "check-io.json"


@pytest.mark.parametrize(
    ("handoff_verdict", "action_verdict", "expected_action_calls"),
    [("allow", "allow", 1), ("allow", "deny", 1), ("deny", "allow", 0)],
)
def test_agent_flow_only_advances_after_allow(
    handoff_verdict, action_verdict, expected_action_calls
):
    checks: PolicyChecks = MockPolicyChecks(EXAMPLES)
    examples = json.loads(EXAMPLES.read_text(encoding="utf-8"))
    handoff = examples["validate_handoff"]
    action = examples["evaluate_action"]
    send = Mock()
    check_action = Mock(wraps=checks.evaluate_action)

    handoff_decision = checks.validate_handoff(
        HandoffIntent.model_validate(handoff[handoff_verdict]["intent"]),
        context=TrustedExecutionContext.model_validate(handoff["context"]),
    )
    assert TypeAdapter(HandoffDecision).dump_python(
        handoff_decision, mode="json"
    ) == handoff[handoff_verdict]["result"]

    if handoff_decision.decision == "allow":
        intent = ActionIntent.model_validate(action[action_verdict]["intent"])
        action_decision = check_action(
            intent,
            context=TrustedExecutionContext.model_validate(action["context"]),
        )
        assert isinstance(action_decision, PolicyDecision)
        assert action_decision.model_dump(mode="json") == action[action_verdict]["result"]
        if action_decision.decision == "allow":
            send(intent)

    assert check_action.call_count == expected_action_calls
    if handoff_verdict == action_verdict == "allow":
        send.assert_called_once_with(ActionIntent.model_validate(action["allow"]["intent"]))
    else:
        send.assert_not_called()


def test_unknown_context_cannot_replay_an_allow_fixture():
    checks: PolicyChecks = MockPolicyChecks(EXAMPLES)
    action = json.loads(EXAMPLES.read_text(encoding="utf-8"))["evaluate_action"]
    intent = ActionIntent.model_validate(action["allow"]["intent"])
    context = TrustedExecutionContext.model_validate(dict(action["context"], policy_version=2))

    with pytest.raises(ValueError, match="No action fixture matches"):
        checks.evaluate_action(intent, context=context)
