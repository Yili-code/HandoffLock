"""Fixture-backed policy checks for the Stage 1 integration demo."""

import json
from pathlib import Path

from pydantic import TypeAdapter

from handofflock.core.models import (
    ActionIntent,
    HandoffDecision,
    HandoffIntent,
    PolicyDecision,
    TrustedExecutionContext,
)


class MockPolicyChecks:
    """Replay sample decisions for exact fixture inputs."""

    def __init__(self, examples_path: Path) -> None:
        examples = json.loads(examples_path.read_text(encoding="utf-8"))
        action = examples["evaluate_action"]
        handoff = examples["validate_handoff"]
        self._action_context = TrustedExecutionContext.model_validate(action["context"])
        self._handoff_context = TrustedExecutionContext.model_validate(handoff["context"])

        self._actions = [
            (
                ActionIntent.model_validate(action[verdict]["intent"]),
                PolicyDecision.model_validate(action[verdict]["result"]),
            )
            for verdict in ("allow", "deny")
        ]
        handoff_result = TypeAdapter(HandoffDecision)
        self._handoffs = [
            (
                HandoffIntent.model_validate(handoff[verdict]["intent"]),
                handoff_result.validate_python(handoff[verdict]["result"]),
            )
            for verdict in ("allow", "deny")
        ]

    def evaluate_action(
        self, intent: ActionIntent, *, context: TrustedExecutionContext
    ) -> PolicyDecision:
        if context == self._action_context:
            for expected, result in self._actions:
                if intent == expected:
                    return result.model_copy(deep=True)
        raise ValueError("No action fixture matches the intent and context")

    def validate_handoff(
        self, intent: HandoffIntent, *, context: TrustedExecutionContext
    ) -> HandoffDecision:
        if context == self._handoff_context:
            for expected, result in self._handoffs:
                if intent == expected:
                    return result.model_copy(deep=True)
        raise ValueError("No handoff fixture matches the intent and context")
