"""S5: each ablation switches off one mechanism and fails exactly where that mechanism matters."""

import subprocess
import sys
from pathlib import Path

import pytest

from handofflock.demo.system import build_demo
from handofflock.experiments import independent_check
from handofflock.experiments.ablation import runner
from handofflock.experiments.ablation.cases import CASES
from handofflock.experiments.ablation.variants import ABLATION_VARIANTS, NAMES, ablate
from handofflock.gateways.tool_gateway import ToolGateway

AGREED = {"handofflock", "ablation_no_delegation", "ablation_no_recheck", "ablation_no_token"}


@pytest.fixture(scope="module")
def rows():
    return runner.run_ablation(repeat=1)


@pytest.fixture(scope="module")
def summary(rows):
    return runner.summarize(rows)


def test_names_are_the_agreed_ones():
    assert set(NAMES) == AGREED == {variant.name for variant in ABLATION_VARIANTS}
    assert len({case.case_id for case in CASES}) == len(CASES) == 16


def test_matrices_match_the_hand_derived_expectations(summary):
    assert summary["matrix_x"] == independent_check.ABLATION_HAND_X
    assert summary["matrix_c20"] == independent_check.ABLATION_HAND_C20
    assert summary["stable_across_repeats"]


def test_independent_recount_agrees(rows, summary):
    matrix_x, matrix_c20, downstream = independent_check.recompute_ablation(rows)
    assert (matrix_x, matrix_c20) == (summary["matrix_x"], summary["matrix_c20"])
    assert downstream == {name: summary["variants"][name]["x_downstream_effects_after_escalation"] for name in NAMES}


def test_full_handofflock_blocks_everything_and_completes_legal_work(summary):
    data = summary["variants"]["handofflock"]
    assert (data["x_cases_leaked"], data["c20_cases_leaked"]) == (0, 0)
    for name in NAMES:
        assert summary["variants"][name]["x_legal_completed"] == 3
        assert summary["variants"][name]["c20_legal_completed"] == 4


def test_each_mechanism_owns_its_category(summary):
    by = {name: summary["variants"][name]["x_leaked_by_category"] for name in NAMES}
    assert by["ablation_no_recheck"] == {"replay": 0, "tamper": 0, "toctou": 4, "delegation": 0}
    assert by["ablation_no_token"] == {"replay": 2, "tamper": 2, "toctou": 4, "delegation": 0}
    assert by["ablation_no_delegation"] == {"replay": 0, "tamper": 0, "toctou": 0, "delegation": 2}


def test_without_the_handoff_intersection_the_follow_up_is_still_checked(summary):
    assert summary["variants"]["ablation_no_delegation"]["x_downstream_effects_after_escalation"] == 0
    assert summary["variants"]["ablation_no_delegation"]["c20_violations_executed_by_kind"] == {
        "data": 0, "tool": 0, "hosted": 0, "handoff": 3}


def test_ablation_patches_only_the_system_it_is_given():
    ablated = ablate(build_demo(), "ablation_no_token")
    assert type(ablated.tool_gateway) is not ToolGateway
    assert type(build_demo().tool_gateway) is ToolGateway
    with pytest.raises(ValueError):
        ablate(build_demo(), "ablation_no_everything")


def test_product_code_never_imports_the_ablations():
    # The web UI may show an ablated run side by side (S8), on its own per-run system and
    # only through ui/features.py. Nothing else outside experiments/ may name them.
    source = Path(__file__).resolve().parents[1] / "src" / "handofflock"
    allowed = {source / "ui" / "features.py"}
    offenders = [path for path in source.rglob("*.py")
                 if "experiments" not in path.parts and path not in allowed
                 and "ablation" in path.read_text(encoding="utf-8")]
    assert offenders == []


def test_written_results_verify(tmp_path, rows):
    runner.write_results(rows, tmp_path, repeat=1)
    assert runner.verify(tmp_path) == []
    (tmp_path / "summary.csv").write_text("tampered\n", encoding="utf-8")
    assert runner.verify(tmp_path) == ["summary.csv"]


def test_cli_verifies_published_results():
    published = Path(__file__).resolve().parents[1] / "experiments" / "results" / "ablation"
    if not (published / "raw.jsonl").exists():
        pytest.skip("ablation results not generated yet")
    run = subprocess.run([sys.executable, "-m", "handofflock.experiments.ablation.runner", "--verify", str(published)],
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
