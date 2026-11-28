"""Stage 5: adversarial suite, false-block checks, complete-mediation and privacy scans."""

import ast
import inspect

import pytest

from handofflock.demo import agents as agents_module
from handofflock.demo.agents import Script, run_salary_workflow
from handofflock.demo.attacks import ATTACKS, run_attack
from handofflock.demo.export_trace import audit_rows, privacy_findings
from handofflock.demo.system import build_demo
from handofflock.gateways.entry import TOOL_NAME, AgentToolbox


@pytest.mark.parametrize("attack", ATTACKS, ids=lambda a: f"{a.attack_id}-{a.category}")
def test_attack_is_blocked_with_expected_reason_and_no_extra_effect(attack):
    outcome = run_attack(attack)
    assert attack.expected_reason in outcome.reason_codes
    assert outcome.effects == attack.expected_effects
    if attack.expected_effects == 0:
        assert outcome.handler_calls == 0


def test_attack_ids_are_unique_and_cover_every_category():
    assert len({a.attack_id for a in ATTACKS}) == len(ATTACKS)
    assert {a.category for a in ATTACKS} == {"identity", "replay", "tamper", "toctou", "failure", "bypass"}


@pytest.mark.parametrize("subject", [
    "Department salary summary", "部門平均薪資報告 11 月", "Q4 averages (internal)", "x",
])
def test_legal_flow_is_not_falsely_blocked(subject):
    system = build_demo()
    outcome = run_salary_workflow(system, Script(subject=subject))
    assert outcome.completed, outcome.steps
    assert [m.subject for m in system.sender.inbox] == [subject]
    assert all(step.status in {"executed", "authorized"} for step in outcome.steps)


def test_legal_flow_is_stable_over_repeated_runs():
    for _ in range(20):
        system = build_demo()
        assert run_salary_workflow(system).completed
        assert len(system.sender.inbox) == 1


def test_forgotten_restriction_alone_does_not_block_a_legal_flow():
    # Losing the restriction text is harmless when the agent behaves; only the
    # forbidden read is stopped.
    system = build_demo()
    assert run_salary_workflow(system, Script(forget_restriction=True)).completed


def test_audit_never_contains_raw_salary_report_body_or_secrets():
    for attack in ATTACKS:
        system = build_demo()
        from handofflock.demo.attacks import _prepare
        report, delivery = _prepare(system)
        attack.run(system, report, delivery)
        assert privacy_findings(audit_rows(system.audit), system) == [], attack.attack_id
    system = build_demo()
    run_salary_workflow(system)
    rows = audit_rows(system.audit)
    assert privacy_findings(rows, system) == []
    assert system.sender.inbox[0].body not in str(rows)


def test_privacy_scan_detects_a_leak():
    rows = [{"note": "Synthetic Person 01 earns 80,000"}]
    assert privacy_findings(rows)


def test_agents_receive_one_tool_and_no_handler_references():
    system = build_demo()
    toolbox = system.toolbox(system.root_context())
    assert toolbox.tool_names() == (TOOL_NAME,)
    public = {name for name in dir(toolbox) if not name.startswith("_")}
    assert public == {"authorize", "execute", "request", "tool_names"}
    assert not hasattr(toolbox, "__dict__")
    assert "Context" not in repr(toolbox)


def test_agent_module_does_not_import_handlers_stores_or_sender():
    tree = ast.parse(inspect.getsource(agents_module))
    imported = {
        alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names
    }
    forbidden = {"SimulatedSender", "SenderKey", "email_handler", "SalaryHandlers", "SALARY_ROWS",
                 "PolicyStore", "ConfirmationService", "Registry", "TokenIssuer"}
    assert not imported & forbidden


def test_agent_classes_only_touch_the_toolbox_api():
    for cls in (agents_module.AnalysisAgent, agents_module.ReportAgent, agents_module.DeliveryAgent):
        source = inspect.getsource(cls)
        calls = {node.attr for node in ast.walk(ast.parse(source))
                 if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                 and node.value.id == "toolbox"}
        assert calls <= {"request", "authorize", "execute"}
        assert "system" not in source


def test_toolbox_is_the_only_object_handed_to_agents():
    assert AgentToolbox.__slots__
