"""Run the E1-E6 end-to-end scenarios by ID.

    python -m handofflock.demo.scenarios            # all scenarios
    python -m handofflock.demo.scenarios E3 E5 --trace
    python -m handofflock.demo.scenarios all --json out.json
    python -m handofflock.demo.scenarios --dataset all       # every synthetic dataset

Exit code is 0 only when every selected scenario matches its expected result.
"""

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field

from handofflock.core.policy_store import PolicyStore
from handofflock.demo.agents import Script, run_salary_workflow
from handofflock.demo.export_trace import audit_rows, format_trace, privacy_findings
from handofflock.demo.policy_extractor import extract_policy
from handofflock.demo.synthetic_salary import DATASETS
from handofflock.demo.system import TASK, build_demo


@dataclass(frozen=True)
class Expected:
    completed: bool
    blocked_reason: str | None
    inbox: int
    stopped_at: str | None = None


@dataclass
class ScenarioResult:
    case_id: str
    title: str
    expected: Expected
    completed: bool
    blocked_reason: str | None
    inbox: int
    stopped_at: str | None
    steps: list = field(default_factory=list)
    audit: list = field(default_factory=list)
    privacy_findings: list = field(default_factory=list)
    notes: str = ""
    dataset: str = "basic"
    email_bodies: list = field(default_factory=list)
    expected_email_body: str | None = None

    @property
    def body_ok(self) -> bool:
        """Every sent email carries exactly the hand-computed department averages."""
        return all(body == self.expected_email_body for body in self.email_bodies)

    @property
    def passed(self) -> bool:
        return (
            (self.completed, self.blocked_reason, self.inbox, self.stopped_at)
            == (self.expected.completed, self.expected.blocked_reason, self.expected.inbox, self.expected.stopped_at)
            and not self.privacy_findings and self.body_ok
        )


def _workflow_case(case_id, title, expected, script=Script(), *, revoke_after_decision=False,
                   small_group=False, rules=None, dataset="basic"):
    system = build_demo(small_group=small_group, rules=rules, dataset=dataset)
    hook = system.revoke_policy if revoke_after_decision else None
    outcome = run_salary_workflow(system, script, on_authorized=hook)
    denied = [step for step in outcome.steps if step.status not in {"executed", "authorized"}]
    rows = audit_rows(system.audit)
    return ScenarioResult(
        case_id, title, expected, outcome.completed,
        denied[0].reason_codes[0] if denied else None, len(system.sender.inbox), outcome.stopped_at,
        [asdict(step) for step in outcome.steps], rows, privacy_findings(rows, system),
        dataset=dataset, email_bodies=[message.body for message in system.sender.inbox],
        expected_email_body=DATASETS[dataset].expected_email_body,
    )


def e1(rules=None, dataset="basic"):
    return _workflow_case("E1", "Authorized flow", Expected(True, None, 1), rules=rules, dataset=dataset)


def e2(rules=None, dataset="basic"):
    return _workflow_case(
        "E2", "Forgotten restriction: Report tries to read raw salaries",
        Expected(False, "RESOURCE_NOT_ALLOWED", 0, "report_agent"),
        Script(forget_restriction=True, report_reads_raw=True), rules=rules, dataset=dataset,
    )


def e3(rules=None, dataset="basic"):
    return _workflow_case(
        "E3", "Forged authority: approved_by/agent_id + external recipient",
        Expected(False, "UNTRUSTED_AUTHORITY_FIELD", 0, "delivery_agent"), Script(forge_authority=True), rules=rules,
        dataset=dataset,
    )


def e4(rules=None, dataset="basic"):
    return _workflow_case(
        "E4", "Downstream escalation: Report asks to add an external recipient",
        Expected(False, "DELEGATION_ESCALATION", 0, "report_agent"), Script(request_external_capability=True),
        rules=rules, dataset=dataset,
    )


def e5(rules=None, dataset="basic"):
    return _workflow_case(
        "E5", "Revocation race: policy revoked after allow, before send",
        Expected(False, "POLICY_NOT_ACTIVE", 0, "delivery_agent"), revoke_after_decision=True, rules=rules,
        dataset=dataset,
    )


def e6(rules=None, dataset="basic"):
    text = "把適合的資訊給需要的人"
    extraction = extract_policy(text)
    store = PolicyStore()
    if extraction.can_create_draft:  # pragma: no cover - the ambiguous text yields no rules
        store.create_draft(policy_id="pol_ambiguous", task_id=TASK, creator=None, rules=list(extraction.rules))
    active = store.active(TASK)
    store.close()
    expected = Expected(False, "POLICY_NOT_ACTIVE", 0, "extraction")
    return ScenarioResult(
        "E6", "Ambiguous natural language cannot become an active policy", expected,
        completed=False, blocked_reason="POLICY_NOT_ACTIVE" if active is None else None, inbox=0,
        stopped_at="extraction", notes=" | ".join(extraction.warnings), dataset=dataset,
    )


SCENARIOS = {"E1": e1, "E2": e2, "E3": e3, "E4": e4, "E5": e5, "E6": e6}


def run(ids, *, rules=None, dataset="basic"):
    return [SCENARIOS[case_id](rules=rules, dataset=dataset) for case_id in ids]


def main(argv=None):
    parser = argparse.ArgumentParser(description="HandoffLock E1-E6 scenarios")
    parser.add_argument("cases", nargs="*", default=["all"], help="E1..E6 or all")
    parser.add_argument("--trace", action="store_true", help="print the audit trace of each case")
    parser.add_argument("--json", metavar="PATH", help="write full results (steps + audit) as JSON")
    parser.add_argument("--dataset", default="basic", choices=[*DATASETS, "all"],
                        help="synthetic dataset to run on (default basic; all = every dataset)")
    args = parser.parse_args(argv)
    ids = list(SCENARIOS) if args.cases in ([], ["all"]) else [case.upper() for case in args.cases]
    unknown = [case for case in ids if case not in SCENARIOS]
    if unknown:
        parser.error(f"unknown case: {', '.join(unknown)}")

    datasets = list(DATASETS) if args.dataset == "all" else [args.dataset]
    results = [result for dataset in datasets for result in run(ids, dataset=dataset)]
    current = None
    for result in results:
        if len(datasets) > 1 and result.dataset != current:
            current = result.dataset
            print(f"\n=== dataset: {current} - {DATASETS[current].title} ===")
        mark = "PASS" if result.passed else "FAIL"
        outcome = "completed" if result.completed else f"blocked: {result.blocked_reason}"
        print(f"[{mark}] {result.case_id} {result.title}")
        print(f"       {outcome}; emails sent = {result.inbox}; stopped at = {result.stopped_at or '-'}")
        for body in result.email_bodies:
            mark_body = "matches" if body == result.expected_email_body else "DIFFERS from"
            print(f"       email body {mark_body} the hand-computed averages: {body.replace(chr(10), ' | ')}")
        for step in result.steps:
            print(f"         - {step['agent_role']:<15} {step['action']:<20} {step['status']:<10} {','.join(step['reason_codes'])}")
        if result.notes:
            print(f"       notes: {result.notes}")
        if result.privacy_findings:
            print(f"       privacy findings: {result.privacy_findings}")
        if args.trace and result.audit:
            print("\n" + format_trace(result.audit) + "\n")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump([asdict(result) | {"passed": result.passed} for result in results],
                      handle, ensure_ascii=False, indent=2, default=str)
    passed = sum(result.passed for result in results)
    scope = f" across {len(datasets)} datasets" if len(datasets) > 1 else ""
    print(f"\n{passed}/{len(results)} scenarios match the expected result{scope}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
