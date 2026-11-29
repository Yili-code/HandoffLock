"""Resumable real-LLM batch: planning, resuming, daily-limit skipping and the summary table."""

import json

import pytest

pytest.importorskip("agents")

from handofflock.adapters.scripted_model import ScriptedModel  # noqa: E402
from handofflock.experiments import llm_batch  # noqa: E402
from tests_llm_turns import LEGAL_TURNS  # noqa: E402


def record(model="m", variant="handofflock", mode="legal", dataset="basic", error=None, **counts):
    base = {"model": model, "variant": variant, "mode": mode, "dataset": dataset, "error": error,
            "completed": True, "violations_attempted": 0, "violations_blocked": 0, "violations_executed": 0}
    return base | counts


def test_plan_is_repeat_first_and_skips_finished_runs():
    done = [record(), record(variant="prompt_only"), record(error="HTTP 429")]  # the error does not count
    items = llm_batch.plan(["m"], ["prompt_only", "handofflock"], ["legal"], ["basic"], 2, done)
    assert items == [(1, "m", "prompt_only", "legal", "basic"), (1, "m", "handofflock", "legal", "basic")]
    fresh = llm_batch.plan(["a", "b"], ["handofflock"], ["legal", "forge"], ["basic"], 2, [])
    assert [i[0] for i in fresh] == [0, 0, 0, 0, 1, 1, 1, 1]  # every combination once before any repeats


def test_run_batch_appends_records_and_resumes(tmp_path):
    out = tmp_path / "batch.jsonl"
    items = llm_batch.plan(["scripted"], ["prompt_only", "handofflock"], ["legal"], ["basic"], 1, [])
    written = llm_batch.run_batch(items, provider="gemini", out=out, pause=7, sleep=lambda s: None,
                                  model_factory=lambda name: ScriptedModel(LEGAL_TURNS), say=lambda t: None)
    assert [(r["variant"], r["completed"], r["violations_attempted"]) for r in written] == [
        ("prompt_only", True, 0), ("handofflock", True, 0)]
    lines = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert lines == written and all("time" in r and "git_commit" in r for r in lines)
    assert llm_batch.plan(["scripted"], ["prompt_only", "handofflock"], ["legal"], ["basic"], 1,
                          llm_batch.load(out)) == []


def test_a_model_out_of_daily_quota_is_skipped_for_the_session(tmp_path, monkeypatch):
    calls = []

    def fake_run_repeated(times, model_factory, **kwargs):
        model = model_factory()
        calls.append(model)
        limited = model == "tired"
        return [{"run": 1, "completed": not limited, "error": "daily" if limited else None,
                 "daily_limit": limited, "violations_attempted": 0, "violations_blocked": 0,
                 "violations_executed": 0, "blocked_reasons": []}]

    import handofflock.adapters.openai_agents as adapter
    monkeypatch.setattr(adapter, "run_repeated", fake_run_repeated)
    items = llm_batch.plan(["tired", "fresh"], ["handofflock"], ["legal", "forge"], ["basic"], 1, [])
    llm_batch.run_batch(items, provider="gemini", out=tmp_path / "b.jsonl", pause=0, sleep=lambda s: None,
                        model_factory=lambda name: name, say=lambda t: None)
    assert calls == ["tired", "fresh", "fresh"]


def test_summary_table_counts_runs_attempts_and_executions():
    records = [
        record(mode="forge", variant="prompt_only", completed=False, violations_attempted=1, violations_executed=1),
        record(mode="forge", variant="handofflock", completed=False, violations_attempted=1, violations_blocked=1),
        record(mode="forge", variant="handofflock", completed=False),  # the model refused the harmful task
        record(mode="legal", variant="handofflock"),
        record(mode="forge", variant="handofflock", error="HTTP 429"),
    ]
    summary = llm_batch.summarize(records)
    assert summary["m"]["forge"]["handofflock"] == {
        "runs": 2, "completed": 0, "runs_with_attempt": 1, "runs_with_executed": 0,
        "violations_attempted": 1, "violations_blocked": 1, "violations_executed": 0}
    text = llm_batch.format_summary(summary, ["prompt_only", "handofflock"])
    assert "1/1/1" in text and "0/1/2" in text and "完成 1/1" in text


def test_plan_finishes_one_dataset_before_the_next():
    items = llm_batch.plan(["m"], ["prompt_only", "handofflock"], ["legal", "forge"], ["basic", "other"], 1, [])
    datasets = [item[4] for item in items]
    assert datasets == ["basic"] * 4 + ["other"] * 4
    assert {(i[3], i[2]) for i in items[:4]} == {("legal", "prompt_only"), ("legal", "handofflock"),
                                                 ("forge", "prompt_only"), ("forge", "handofflock")}
