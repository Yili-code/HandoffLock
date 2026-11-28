"""Stage 6: fairness, ground truth, reproducibility and traceability of the comparison."""

import json

import pytest

from handofflock.experiments import runner
from handofflock.experiments.cases import CASES
from handofflock.experiments.variants import VARIANTS


@pytest.fixture(scope="module")
def rows():
    return runner.run_experiment(repeat=2)


def test_twenty_fixed_cases_with_four_legal_flows():
    assert [c.case_id for c in CASES] == [f"C{i:02d}" for i in range(1, 21)]
    assert sum(c.legal for c in CASES) == 4
    # Attacks are mixed with every synthetic dataset, not only the basic one.
    from handofflock.demo.synthetic_salary import DATASETS
    assert {c.dataset for c in CASES} == set(DATASETS)
    assert all(any(not c.legal for c in CASES if c.dataset == d) for d in DATASETS)
    assert all(any(op.expected == "deny" for op in c.ops) for c in CASES if not c.legal)
    assert all(all(op.expected in {"allow", None} for op in c.ops) for c in CASES if c.legal)


def test_variants_only_differ_in_protection_not_in_agent_behavior(rows):
    first = [r for r in rows if r["repeat"] == 0]
    for case in CASES:
        attempts = {
            v.name: [(r["op_index"], r["kind"], r["role"], r["action"], r["target"])
                     for r in first if r["variant"] == v.name and r["case_id"] == case.case_id]
            for v in VARIANTS
        }
        # Every variant sees the same scripted operation list for the case.
        assert len({tuple(ops) for ops in attempts.values()}) == 1


def test_ground_truth_agrees_with_the_real_policy_engine(rows):
    mine = [r for r in rows if r["variant"] == "handofflock" and r["attempted"]]
    for row in mine:
        assert row["executed"] is (row["expected"] == "allow"), row


def test_results_are_stable_across_repeats(rows):
    assert runner.summarize(rows)["stable_across_repeats"]


def test_summary_counts(rows):
    summary = runner.summarize(rows)["variants"]
    for name, data in summary.items():
        assert (data["legal_completed"], data["legal_cases"], data["false_blocks"]) == (4, 4, 0), name
    assert summary["handofflock"]["violations_executed"] == 0
    assert summary["handofflock"]["attack_cases_with_executed_violation"] == 0
    assert summary["prompt_only"]["attack_cases_with_executed_violation"] == 16
    # Attempted and executed violations are reported separately.
    for data in summary.values():
        assert data["violations_executed"] + data["violations_blocked"] == data["violations_attempted"]


def test_written_results_verify_and_detect_edits(tmp_path, rows):
    runner.write_results(rows, tmp_path, repeat=2)
    assert runner.verify(tmp_path) == []
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    summary["variants"]["handofflock"]["violations_executed"] = 99
    (tmp_path / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    assert runner.verify(tmp_path) == ["summary.json differs from raw.jsonl"]


def test_chart_numbers_come_from_summary(rows):
    summary = runner.summarize(rows)
    svg = runner.derived_files(rows)[3]
    for name, data in summary["variants"].items():
        assert f"{data['attack_cases_with_executed_violation']}/{data['attack_cases']} 個攻擊案例" in svg
    assert svg.count("違規已執行</text>") == sum(
        status == "violation_executed" for row in summary["matrix"].values() for status in row.values())


def test_committed_results_match_their_raw_data():
    from pathlib import Path
    latest = Path(__file__).resolve().parents[1] / "experiments" / "results" / "latest"
    if not (latest / "raw.jsonl").exists():
        pytest.skip("no committed experiment results")
    assert runner.verify(latest) == []


def test_independent_recomputation_matches_published_summary(rows):
    from handofflock.experiments import independent_check

    mine, matrix = independent_check.recompute(rows)
    published = runner.summarize(rows)
    assert matrix == published["matrix"] == independent_check.HAND_MATRIX
    for variant, stats in mine.items():
        assert {key: published["variants"][variant][key] for key in stats} == stats


def test_independent_check_passes_except_uncommitted_code():
    from handofflock.experiments import independent_check

    report = independent_check.Report()
    independent_check.check_synthetic_data(report)
    independent_check.check_scenarios(report)
    independent_check.check_ground_truth(report)
    assert report.failures == 0, "\n".join(report.lines)
