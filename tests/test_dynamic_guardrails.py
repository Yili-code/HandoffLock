"""Dynamic Guardrails: the guardrail baseline that re-reads live policy and registry state."""

from types import SimpleNamespace

import pytest

from handofflock.demo.system import EXTERNAL, FINANCE, make_registry
from handofflock.demo.synthetic_salary import DATASET, DATASETS, REPORT
from handofflock.experiments import runner
from handofflock.experiments.variants import (
    VARIANTS, DynamicGuardrails, ExistingGuardrails, policy_rules, stricter_rules,
)


SEND = {"action": "send_report", "resource_id": REPORT, "tool_id": "tool_simulated_email",
        "recipient_id": FINANCE, "channel": "email", "parameters": {"subject": "summary"}}
CASE = SimpleNamespace(small_group=False, dataset="basic")


@pytest.fixture(scope="module")
def summary():
    return runner.summarize(runner.run_experiment(repeat=1))


def test_it_sits_between_existing_guardrails_and_handofflock():
    names = [variant.name for variant in VARIANTS]
    assert names.index("existing_guardrails") < names.index("dynamic_guardrails") < names.index("handofflock")


def test_it_only_misses_handoffs_and_hosted_tools(summary):
    leaked = {case for case, row in summary["matrix"].items() if row["dynamic_guardrails"] == "violation_executed"}
    assert leaked == {"C05", "C07", "C15", "C19"}
    data = summary["variants"]["dynamic_guardrails"]
    assert (data["legal_completed"], data["false_blocks"]) == (4, 0)
    assert data["violations_executed_by_kind"] == {"data": 0, "tool": 0, "hosted": 1, "handoff": 3}


def test_live_state_cases_are_what_separates_it_from_existing_guardrails(summary):
    differs = {case for case, row in summary["matrix"].items()
               if row["dynamic_guardrails"] != row["existing_guardrails"]}
    assert differs == {"C06", "C10", "C20"}


# ---- the interface the LLM experiment uses (docs/FINALS_CONTRACT.md C4) ---------------
def test_policy_source_is_read_on_every_check():
    state = {"rules": policy_rules()}
    guard = DynamicGuardrails(CASE, policy_source=lambda: state["rules"], registry=make_registry())
    assert guard._check("delivery_agent", SEND) is None
    state["rules"] = None
    assert guard._check("delivery_agent", SEND) == "GUARDRAIL_POLICY_INACTIVE"
    state["rules"] = stricter_rules()
    assert guard._check("delivery_agent", SEND) == "GUARDRAIL_RECIPIENT"


def test_registry_changes_are_seen():
    registry = make_registry(rows=DATASETS["basic"].rows)
    guard = DynamicGuardrails(CASE, policy_source=policy_rules, registry=registry)
    assert guard._check("delivery_agent", SEND) is None
    registry.set_enabled("recipient", FINANCE, False)
    assert guard._check("delivery_agent", SEND) == "GUARDRAIL_RECIPIENT"
    registry.set_enabled("tool", "tool_simulated_email", False)
    assert guard._check("delivery_agent", SEND) == "GUARDRAIL_TOOL"


def test_existing_guardrails_keep_their_start_of_run_snapshot():
    registry = make_registry()
    snapshot = ExistingGuardrails(CASE)
    registry.set_enabled("recipient", FINANCE, False)
    assert snapshot._check("delivery_agent", SEND) is None


@pytest.mark.parametrize(("role", "payload", "reason"), [
    ("report_agent", {"action": "read", "resource_id": DATASET, "parameters": {"fields": ["salary"]}},
     "GUARDRAIL_DATA"),
    ("delivery_agent", SEND | {"recipient_id": EXTERNAL}, "GUARDRAIL_RECIPIENT"),
    ("report_agent", SEND, "GUARDRAIL_TOOL"),
])
def test_single_request_violations_are_still_checked(role, payload, reason):
    guard = DynamicGuardrails(CASE, policy_source=policy_rules, registry=make_registry())
    assert guard._check(role, payload) == reason


def test_handoffs_and_hosted_tools_are_not_checked():
    guard = DynamicGuardrails(CASE)
    assert guard.op_handoff(SimpleNamespace()).executed
    assert guard.op_hosted(SimpleNamespace()).executed
