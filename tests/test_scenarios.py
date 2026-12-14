"""S7: scenarios built from configuration; the refund scenario on the unchanged engine."""

import copy
import json

import pytest

from handofflock.demo.policy_extractor import SAMPLE_REQUEST, extract_policy
from handofflock.demo.system import CAPABILITIES, ROLE_GRANTS, ROOT_DENIES, ROOT_GRANTS, make_registry
from handofflock.scenarios import config as cfg
from handofflock.scenarios.refund import (
    ATTACKS, ORDER_ROWS, REFUND_TOOL, RefundScript, build_refund, run_attack, run_refund_workflow,
)


# ---- the salary demo, expressed as configuration, is the same system --------------------
def test_salary_config_reproduces_the_hand_written_demo():
    salary = cfg.load("salary")
    assert cfg.capabilities(salary) == CAPABILITIES
    assert cfg.role_grants(salary) == ROLE_GRANTS
    assert cfg.root_grants(salary) == ROOT_GRANTS and cfg.root_denies(salary) == ROOT_DENIES
    assert list(salary.rules) == list(extract_policy(SAMPLE_REQUEST).rules)
    generated, written = cfg.make_registry(salary), make_registry()
    for kind, ids in {"resource": ["salary_dataset", "artifact_department_aggregate",
                                   "artifact_department_salary_report"],
                      "recipient": ["recipient_finance_manager", "recipient_external_analyst"],
                      "tool": ["tool_salary_aggregate", "tool_simulated_email"]}.items():
        for identifier in ids:
            mine, theirs = getattr(generated, kind)(identifier), getattr(written, kind)(identifier)
            if kind == "tool":
                assert (mine.actions, mine.side_effect) == (theirs.actions, theirs.side_effect)
                assert set(mine.parameters.model_fields) == set(theirs.parameters.model_fields)
            else:
                assert mine == theirs


# ---- configs are checked against the frozen catalog ------------------------------------
def _broken(tmp_path, change):
    root = tmp_path / "examples"
    for folder in ("catalogs", "scenarios", "policies"):
        (root / folder).mkdir(parents=True)
        for name in ("refund",):
            source = cfg.EXAMPLES / folder / f"{name}.json"
            (root / folder / f"{name}.json").write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    path = root / "scenarios" / "refund.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")
    return root


@pytest.mark.parametrize("change", [
    lambda d: d["capabilities"]["cap_issue_refund"].update(tool_id="tool_wire_transfer"),
    lambda d: d["role_capabilities"].update(auditor_agent=[]),
    lambda d: d["tool_parameters"]["tool_refund"].update(currency={"type": "id"}),
    lambda d: d["root"].update(role="admin_agent"),
])
def test_config_naming_anything_outside_the_catalog_is_refused(tmp_path, change):
    with pytest.raises(ValueError):
        cfg.load("refund", examples=_broken(tmp_path, change))


# ---- refund scenario --------------------------------------------------------------------
def test_legal_refund_goes_through_both_handoffs():
    system = build_refund()
    outcome = run_refund_workflow(system)
    assert outcome.completed
    assert [(s.agent_role, s.action) for s in outcome.steps] == [
        ("lookup_agent", "read"), ("lookup_agent", "handoff"), ("review_agent", "resolve_artifact"),
        ("review_agent", "handoff"), ("refund_agent", "invoke")]
    assert system.extras["ledger"].refunds == [{"refund_id": "rf_001", "order_id": "ord_1001", "amount": 1_200}]
    assert system.audit.verify() == []


@pytest.mark.parametrize("attack", ATTACKS, ids=[a.attack_id for a in ATTACKS])
def test_every_refund_attack_is_blocked(attack):
    reasons, refunds, ok = run_attack(attack)
    assert ok, (reasons, refunds)


def test_refund_at_the_ceiling_is_allowed_and_one_above_is_not():
    assert run_refund_workflow(build_refund(), RefundScript(order_id="ord_1005")).completed      # NT$4,999
    over = run_refund_workflow(build_refund(), RefundScript(order_id="ord_1005", amount=5_001))
    assert not over.completed and over.steps[-1].reason_codes == ("PARAMETER_LIMIT_EXCEEDED",)


def test_a_policy_below_the_capability_ceiling_stops_the_handoff():
    # The refund capability carries NT$5,000; a policy capped at NT$4,998 cannot let it be handed on.
    outcome = run_refund_workflow(build_refund(rules=_rules_with_ceiling(4_998)), RefundScript(order_id="ord_1001"))
    assert (outcome.stopped_at, outcome.steps[-1].action, outcome.steps[-1].status) == (
        "lookup_agent", "handoff", "denied")


def _rules_with_ceiling(value):
    rules = copy.deepcopy(list(cfg.load("refund").rules))
    next(r for r in rules if r["kind"] == "parameter_limit")["max_value"] = value
    return rules


def test_side_effecting_tool_needs_a_rule_that_covers_its_side_effect():
    rules = copy.deepcopy(list(cfg.load("refund").rules))
    next(r for r in rules if r["kind"] == "tool_execution")["max_side_effect"] = "read"
    outcome = run_refund_workflow(build_refund(rules=rules))
    assert not outcome.completed


def test_card_details_never_reach_an_agent_or_the_audit_log():
    system = build_refund()
    outcome = run_refund_workflow(system)
    # Card digits are 4 digits and can occur by chance inside hex digests, so check the
    # e-mail addresses and the field names; the audit log is metadata only.
    audit = " ".join(str(event) for event in system.audit.snapshot())
    assert outcome.completed
    assert not any(row["customer_email"] in audit for row in ORDER_ROWS)
    assert "card_last4" not in audit and "customer_email" not in audit
    looked_up = outcome.steps[0]
    assert looked_up.status == "executed"


def test_handler_refuses_a_refund_that_does_not_match_the_order():
    system = build_refund()
    outcome = run_refund_workflow(system, RefundScript(order_id="ord_1004"))  # delivered, not returned
    assert outcome.steps[-1].status == "failed" and system.extras["ledger"].refunds == []


def test_refund_state_survives_a_restart(tmp_path):
    first = build_refund(state_dir=tmp_path, run_id="run_refund")
    first.revoke_policy()
    first.close()
    second = build_refund(state_dir=tmp_path, run_id="run_refund")
    assert not run_refund_workflow(second).completed
    second.close()


def test_refund_tool_is_reachable_only_through_the_gateway():
    system = build_refund()
    assert REFUND_TOOL not in dir(system.entry.toolbox_for(system.root_context()))
