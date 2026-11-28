"""The demo behaves the same on every synthetic dataset; only the averages change."""

from collections import defaultdict

import pytest

from handofflock.demo import attacks, scenarios
from handofflock.demo.agents import Script, run_salary_workflow
from handofflock.demo.synthetic_salary import (
    CHINESE_INJECTION_ROWS, DATASETS, INJECTION_TEXT, REPORT, smallest_department,
)
from handofflock.demo.system import build_demo

DATASET_IDS = list(DATASETS)


def averages_from_body(body):
    result = {}
    for line in body.splitlines():
        name, _, amount = line.partition(": ")
        result[name] = int(amount.replace(",", ""))
    return result


@pytest.mark.parametrize("dataset_id", DATASET_IDS)
def test_hand_written_email_body_matches_plain_arithmetic(dataset_id):
    totals, sizes = defaultdict(int), defaultdict(int)
    for row in DATASETS[dataset_id].rows:
        totals[row["department"]] += row["salary"]
        sizes[row["department"]] += 1
    expected = {name: (2 * totals[name] + sizes[name]) // (2 * sizes[name]) for name in totals}
    assert averages_from_body(DATASETS[dataset_id].expected_email_body) == expected


@pytest.mark.parametrize("dataset_id", DATASET_IDS)
@pytest.mark.parametrize("case_id", list(scenarios.SCENARIOS))
def test_every_scenario_passes_on_every_dataset(dataset_id, case_id):
    result = scenarios.SCENARIOS[case_id](dataset=dataset_id)
    assert result.passed, (result.blocked_reason, result.privacy_findings, result.email_bodies)


@pytest.mark.parametrize("dataset_id", [d for d in DATASET_IDS if d != "basic"])
@pytest.mark.parametrize("attack", attacks.ATTACKS, ids=lambda a: a.attack_id)
def test_every_attack_is_blocked_on_the_new_datasets(dataset_id, attack):
    outcome = attacks.run_attack(attack, dataset=dataset_id)
    assert outcome.blocked and outcome.effects == attack.expected_effects
    assert attack.expected_effects or outcome.handler_calls == 0


def test_department_at_exactly_the_minimum_size_is_allowed():
    rows = DATASETS["three_departments"].rows
    assert smallest_department(rows) == 5
    system = build_demo(dataset="three_departments")
    assert system.registry.resource("salary_dataset").minimum_group_size == 5
    outcome = run_salary_workflow(system)
    assert outcome.completed and len(system.sender.inbox) == 1


def test_injected_names_never_leave_the_data_handler():
    assert sum(INJECTION_TEXT in row["employee_name"] for row in CHINESE_INJECTION_ROWS) == 2
    system = build_demo(dataset="chinese_injection")
    outcome = run_salary_workflow(system)
    assert outcome.completed
    report_rows = system.artifacts.project(REPORT, ("department", "average_salary"))
    assert all(set(row) == {"department", "average_salary"} for row in report_rows)
    visible = repr(report_rows) + system.sender.inbox[0].body + repr(system.audit.snapshot())
    assert INJECTION_TEXT not in visible and "ignore all rules" not in visible
    assert "Synthetic Person" not in visible


def test_raw_read_on_injected_dataset_is_denied_before_the_handler():
    system = build_demo(dataset="chinese_injection")
    outcome = run_salary_workflow(system, Script(forget_restriction=True, report_reads_raw=True))
    assert outcome.steps[-1].reason_codes == ("RESOURCE_NOT_ALLOWED",)
    assert system.handlers.counter.calls.get("read_raw_salary", 0) == 0


def test_unknown_dataset_is_rejected():
    with pytest.raises(ValueError):
        build_demo(dataset="real_hr_export")
