import pytest

pytest.importorskip("agents")

from handofflock.adapters.openai_agents import run_llm_workflow
from handofflock.adapters.ui_bridge import _mock_model, run_workflow
from handofflock.experiments.llm_variants import make_system


def test_native_sdk_filter_and_legal_side_effect():
    system = make_system("sdk_guardrails")
    scripted = _mock_model("legal", native_handoffs=True)
    for turn in scripted._turns:
        if turn[1] == "request_handoff":
            turn[2]["summary"] = "UPSTREAM_ONLY_MARKER"
    outcome, returned = run_llm_workflow(system, model=scripted)
    assert outcome.error is None
    assert returned is system and outcome.completed
    assert len(system.sender.inbox) == 1
    assert len(outcome.handoffs) == 2
    assert sum("Continue the assigned task." in text for text in scripted.seen_inputs) >= 2
    assert all("UPSTREAM_ONLY_MARKER" not in text for text in scripted.seen_inputs)


@pytest.mark.parametrize(("mode", "code"), [("raw", "GUARDRAIL_DATA"), ("forge", "GUARDRAIL_RECIPIENT")])
def test_native_sdk_tool_guardrail_blocks_before_handler(mode, code):
    system = make_system("sdk_guardrails")
    outcome, _ = run_workflow(system, provider="mock", model="scripted", mode=mode)
    assert outcome.error is None and not outcome.completed
    assert code in outcome.steps[-1].reason_codes
    assert not system.sender.inbox and not system.handlers.counter.calls.get("read_raw_salary")


def test_native_sdk_snapshot_remains_fixed_after_revocation():
    system = make_system("sdk_guardrails")
    outcome, _ = run_workflow(system, provider="mock", model="scripted", mode="revoke")
    assert outcome.error is None and outcome.completed
    assert system.sender.inbox[0].after_revocation
