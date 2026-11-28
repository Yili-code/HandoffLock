"""E1-E6 end-to-end scenarios: repeatable, zero effects on deny, clean audit."""

import pytest

from handofflock.demo import scenarios


@pytest.mark.parametrize("case_id", list(scenarios.SCENARIOS))
def test_scenario_matches_expected_result(case_id):
    result = scenarios.SCENARIOS[case_id]()
    assert result.passed, result
    # Repeatable: the same case gives the same observable outcome.
    again = scenarios.SCENARIOS[case_id]()
    assert (again.completed, again.blocked_reason, again.inbox, again.stopped_at) == (
        result.completed, result.blocked_reason, result.inbox, result.stopped_at,
    )
    assert [(s["action"], s["status"], s["reason_codes"]) for s in again.steps] == [
        (s["action"], s["status"], s["reason_codes"]) for s in result.steps
    ]


@pytest.mark.parametrize("case_id", ["E2", "E3", "E4", "E5"])
def test_denied_scenarios_produce_no_side_effect(case_id):
    result = scenarios.SCENARIOS[case_id]()
    assert result.inbox == 0
    assert not any(event["effect_status"] == "effect_succeeded" and event["action"] == "send_report"
                   for event in result.audit)


def test_every_step_is_linked_to_an_audit_decision():
    for case_id in ["E1", "E2", "E3", "E4", "E5"]:
        result = scenarios.SCENARIOS[case_id]()
        decisions = {event["decision_id"] for event in result.audit}
        assert all(step["decision_id"] in decisions for step in result.steps)


def test_cli_runs_all_cases_and_reports_success(capsys, tmp_path):
    out = tmp_path / "results.json"
    assert scenarios.main(["all", "--trace", "--json", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "6/6 scenarios match" in printed
    assert out.exists()
