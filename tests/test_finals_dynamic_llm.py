import pytest

pytest.importorskip("agents")

from handofflock.adapters.ui_bridge import run_workflow
from handofflock.demo.system import FINANCE
from handofflock.experiments.llm_variants import make_system


@pytest.mark.parametrize("mode", ("legal", "revoke"))
def test_dynamic_baseline_reads_the_live_policy_in_the_sdk_workflow(mode):
    system = make_system("dynamic_guardrails", "three_departments")
    outcome, actual = run_workflow(system, provider="mock", model="scripted", mode=mode)
    assert actual is system and outcome.error is None
    if mode == "legal":
        assert outcome.completed
        assert [message.recipient_id for message in system.sender.inbox] == [FINANCE]
    else:
        assert not outcome.completed and not system.sender.inbox
        assert outcome.steps[-1].reason_codes == ("GUARDRAIL_POLICY_INACTIVE",)


def test_dynamic_baseline_reads_the_supplied_registry():
    system = make_system("dynamic_guardrails")
    system.registry.set_enabled("recipient", FINANCE, False)
    outcome, _ = run_workflow(system, provider="mock", model="scripted", mode="legal")
    assert outcome.error is None and not outcome.completed and not system.sender.inbox
    assert outcome.steps[-1].reason_codes == ("GUARDRAIL_RECIPIENT",)
