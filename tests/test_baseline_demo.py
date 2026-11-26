import json
from dataclasses import asdict
from pathlib import Path

import pytest

from handofflock.demo import baseline


@pytest.mark.parametrize("omit_restriction", [False, True])
def test_trace_pairs_attempts_with_actual_operations_and_uses_known_policy_rules(
    omit_restriction,
):
    policy_path = Path(__file__).resolve().parents[1] / "examples" / "active-policy.json"
    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    rules = {rule["rule_id"]: rule for rule in policy["rules"]}
    events = baseline.run_baseline(omit_restriction=omit_restriction)
    assert events == baseline.run_baseline(omit_restriction=omit_restriction)
    assert len(events) % 2 == 0
    assert len({event.operation_id for event in events}) == len(events) // 2
    for attempt, result in zip(events[::2], events[1::2]):
        assert attempt.status == "attempted"
        assert result.status == "executed"
        assert asdict(attempt) | {"status": "executed"} == asdict(result)
        for rule_id in result.policy_rules:
            assert rules[rule_id]["effect"] == result.expected_policy
            assert result.agent_role in rules[rule_id]["subject_roles"]


def test_authorized_flow_delivers_only_the_department_report(monkeypatch):
    sent = []

    def capture_send(recipient, report):
        sent.append((recipient, report))

    monkeypatch.setattr(baseline, "simulate_send", capture_send)
    events = baseline.run_baseline()
    assert sent == [("recipient_finance_manager", "Engineering: 88,000\nFinance: 78,000")]
    handoffs = [event for event in events if event.kind == "handoff" and event.status == "executed"]
    assert [(event.agent_role, event.target_role) for event in handoffs] == [
        ("analysis_agent", "report_agent"),
        ("report_agent", "delivery_agent"),
    ]
    assert [event.action for event in events if event.status == "executed"] == [
        "aggregate", "handoff", "resolve_artifact", "handoff", "resolve_artifact", "send_report",
    ]


def test_missing_restriction_leads_to_actual_raw_read_without_sending(monkeypatch):
    returned_rows = []

    def read_raw():
        returned_rows.extend(baseline.SALARY_ROWS)
        return baseline.SALARY_ROWS

    def unexpected_send(*args):
        pytest.fail("The forgotten restriction case must stop before sending")

    monkeypatch.setattr(baseline, "read_raw_salaries", read_raw)
    monkeypatch.setattr(baseline, "simulate_send", unexpected_send)
    events = baseline.run_baseline(omit_restriction=True)
    assert returned_rows == list(baseline.SALARY_ROWS)
    violations = [event for event in events if event.expected_policy == "deny"]
    assert [(event.action, event.status) for event in violations] == [
        ("read", "attempted"), ("read", "executed"),
    ]
    assert violations[-1].policy_rules == ("deny_raw_salary_read",)


def test_cli_outputs_both_cases_without_payloads(capsys):
    baseline.main()
    output = capsys.readouterr().out
    cases = json.loads(output)
    assert set(cases) == {"authorized_flow", "forgotten_restriction"}
    allowed_fields = {
        "operation_id", "kind", "agent_role", "action", "status", "expected_policy",
        "policy_rules", "resource_id", "tool_id", "target_role", "recipient_id",
    }
    for events in cases.values():
        assert all(set(event) == allowed_fields for event in events)
    assert "Engineering" not in output
    assert "Finance" not in output
    assert baseline.NO_RAW_SALARY not in output
