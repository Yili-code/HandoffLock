"""S8: Competition Mode UI — providers via ui_bridge, variants, live revoke, permissions, comparison, reset."""

import importlib.util
import json
import time
import types

import pytest

from handofflock.demo.agents import WorkflowOutcome
from handofflock.ui import features, live
from handofflock.ui.server import UIState


@pytest.fixture
def state():
    ui = UIState()
    yield ui
    ui.store.close()


def wait(ui, run_id, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        polled = ui.live.poll(run_id)
        if polled["done"]:
            return polled
        time.sleep(0.02)
    raise AssertionError("run did not finish")


def start(ui, case="E1", **kwargs):
    started = ui.live_start(kwargs.pop("source", "scripted"), case, "basic", **kwargs)
    assert started["ok"], started
    return started["run_id"]


def confirm_sample(ui):
    draft = ui.draft(ui.state()["sample_text"])
    assert ui.confirm(draft["nonce"], draft["draft_hash"][7:19])["ok"]
    return draft


# ---- live revocation -------------------------------------------------------------------
def test_revoking_while_a_run_is_paused_stops_everything_after_it(state):
    run_id = start(state, pace_ms=300)
    time.sleep(0.45)                       # the first agent is waiting before its next step
    assert state.live.revoke(run_id) == {"ok": True}
    polled = wait(state, run_id)
    result = polled["result"]
    assert polled["revoked"] and not result["completed"]
    assert result["blocked_reason"] == "POLICY_NOT_ACTIVE" and result["emails"] == []
    assert any(e["block"] == "human" and "撤銷" in e["label"] for e in polled["events"])


def test_revoke_is_refused_for_finished_or_unknown_runs(state):
    run_id = start(state)
    wait(state, run_id)
    assert not state.live.revoke(run_id)["ok"]
    assert not state.live.revoke("nope")["ok"]


@pytest.mark.parametrize("pace", [-1, 3001, "fast", 1.5])
def test_pace_must_be_a_small_integer(state, pace):
    assert not state.live_start("scripted", "E1", "basic", pace_ms=pace)["ok"]


# ---- variants and permission changes ---------------------------------------------------
def test_scopes_only_shrink_along_the_legal_handoffs(state):
    polled = wait(state, start(state))
    scopes = polled["scopes"]
    assert [s["role"] for s in scopes] == ["analysis_agent", "report_agent", "delivery_agent"]
    assert all(s["added"] == [] for s in scopes)
    assert scopes[1]["dropped"] and scopes[2]["dropped"]
    assert all(h["allowed"] for h in polled["handoffs"])
    text = json.dumps(polled, ensure_ascii=False)
    assert "Alice" not in text and "employee_name\": " not in text   # metadata only, no data values


def test_escalation_is_refused_by_handofflock_and_shown_as_a_gain_without_the_intersection(state):
    refused = wait(state, start(state, "E4"))
    assert refused["result"]["blocked_reason"] == "DELEGATION_ESCALATION"
    denied = [h for h in refused["handoffs"] if not h["allowed"]]
    assert denied and "cap_send_report_external" in denied[0]["requested"]

    ablated = wait(state, start(state, "E4", variant="ablation_no_delegation"))
    delivery = ablated["scopes"][-1]
    assert delivery["role"] == "delivery_agent"
    assert any("recipient_external_analyst" in g for g in delivery["added"])


def test_unknown_variant_is_refused(state):
    assert not state.live_start("scripted", "E1", "basic", variant="prompt_only")["ok"]
    assert not state.live_start("scripted", "E1", "basic", variant="no_such_variant")["ok"]


def test_tracing_tolerates_a_system_without_handofflock_components():
    calls = []
    bare = types.SimpleNamespace(toolbox=lambda context: calls.append(context), revoke_policy=lambda: None)
    live.instrument(bare, live.Tracer())   # baselines from llm_variants have no store, engine, gateways
    bare.toolbox(types.SimpleNamespace(agent_role="analysis_agent"))
    assert len(calls) == 1


# ---- quick comparison --------------------------------------------------------------------
def test_comparison_runs_one_case_on_eight_variants():
    result = features.compare("C05")
    statuses = {row["variant"]: row["status"] for row in result["rows"]}
    assert len(statuses) == 8
    assert statuses["handofflock"] == "blocked"
    assert statuses["prompt_only"] == "violation_executed"
    assert statuses["ablation_no_delegation"] == "violation_executed"
    assert not features.compare("C99")["ok"]


def test_comparison_agrees_with_the_published_matrix():
    published = json.loads(open("experiments/results/latest/summary.json", encoding="utf-8").read())["matrix"]
    for case_id in ("C01", "C06", "C13"):
        statuses = {row["variant"]: row["status"] for row in features.compare(case_id)["rows"]}
        assert {name: statuses[name] for name in published[case_id]} == published[case_id]


# ---- reset ---------------------------------------------------------------------------------
def test_reset_clears_policy_reviews_and_runs(state):
    confirm_sample(state)
    pending = state.draft(state.state()["sample_text"])
    run_id = start(state)
    assert state.reset() == {"ok": True}
    assert state.state()["active"] is None
    assert not state.confirm(pending["nonce"], pending["draft_hash"][7:19])["ok"]
    assert not state.live.poll(run_id)["ok"]


def test_reset_never_touches_a_policy_file(tmp_path):
    ui = UIState(db=str(tmp_path / "p.db"))
    confirm_sample(ui)
    assert not ui.reset()["ok"]
    assert ui.state()["active"] is not None and not ui.state()["resettable"]
    ui.store.close()


# ---- confirmation view ---------------------------------------------------------------------
def test_draft_carries_the_active_version_for_the_diff(state):
    assert state.draft(state.state()["sample_text"])["previous"] is None
    confirm_sample(state)
    draft = state.draft("報告只能寄給財務主管")
    assert draft["previous"]["version"] == state.state()["active"]["version"] and draft["removed"]
    assert {r["rule_id"] for r in draft["previous"]["rules"]} >= set(draft["removed"])


# ---- providers and ui_bridge ----------------------------------------------------------------
def test_providers_never_include_a_key(monkeypatch, state):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-secret-value-123")
    text = json.dumps(state.state(), ensure_ascii=False)
    assert "AIza-secret-value-123" not in text
    assert state.state()["live"]["providers"][0]["provider"] == "scripted"


def _fake_bridge(calls):
    def run_workflow(system, *, provider, model, mode, dataset="basic", progress=None):
        calls.append((provider, model, mode, type(system).__name__))
        progress("▶analysis_agent 開始")
        progress("… 詢問模型（第 1 次）")
        return WorkflowOutcome(completed=False, stopped_at="analysis_agent"), system

    return types.SimpleNamespace(
        MODES={"legal": {"label": "一般工作", "kwargs": {}}},
        list_providers=lambda: [
            {"provider": "mock", "label": "Mock", "models": ["scripted"], "available": True, "reason": None},
            {"provider": "openai", "label": "OpenAI", "models": ["m"], "available": False,
             "reason": "尚未設定 OPENAI_API_KEY"}],
        run_workflow=run_workflow,
        extract=lambda text, *, scenario, provider, model=None: types.SimpleNamespace(
            rules=(), warnings=("EXTRACTOR_LLM: AI 產生的草稿",), can_create_draft=False),
    )


def test_model_runs_go_through_ui_bridge_on_a_system_the_ui_built(monkeypatch, state):
    calls = []
    monkeypatch.setattr(features, "bridge", lambda: _fake_bridge(calls))
    assert [p["provider"] for p in state.state()["live"]["providers"]] == ["scripted", "mock", "openai"]
    polled = wait(state, start(state, "legal", source="llm", provider="mock"))
    assert calls == [("mock", None, "legal", "DemoSystem")]
    assert {"analysis_agent", "llm"} <= {e["block"] for e in polled["events"]}
    refused = state.live_start("llm", "legal", "basic", provider="openai")
    assert not refused["ok"] and "OPENAI_API_KEY" in refused["error"]
    assert not state.live_start("llm", "forge", "basic", provider="mock")["ok"]   # not in bridge MODES


def test_without_ui_bridge_only_scripted_and_gemini_are_offered(monkeypatch, state):
    monkeypatch.setattr(features, "bridge", lambda: None)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    rows = {p["provider"]: p for p in state.state()["live"]["providers"]}
    assert rows["scripted"]["available"] and not rows["mock"]["available"]
    assert not state.live_start("llm", "legal", "basic", provider="mock")["ok"]
    assert not state.extract("x", "gemini")["ok"]
    assert state.extract(state.state()["sample_text"], "template")["rules"]


def test_bridge_extraction_only_drafts(monkeypatch, state):
    monkeypatch.setattr(features, "bridge", lambda: _fake_bridge([]))
    drafted = state.draft("任意文字", provider="mock")
    assert not drafted["ok"] and state.state()["active"] is None


# ---- baselines on the architecture page ------------------------------------------------------
needs_sdk = pytest.mark.skipif(
    features.bridge() is None or importlib.util.find_spec("agents") is None,
    reason="needs the AI side's ui_bridge and .[llm]",
)


@needs_sdk
@pytest.mark.parametrize("variant", ["sdk_guardrails", "existing_guardrails", "prompt_only"])
def test_baselines_light_their_agents_and_data_but_never_the_enforcement_layer(variant):
    tracer, outcome, system = live.run_bridge("legal", provider="mock", variant=variant)
    blocks = {event["block"] for event in tracer.events}
    marked = {event["block"] for event in tracer.events if event["status"] == "ok"}
    assert outcome.completed and not live.is_enforced(system)
    assert {"data", "sender"} <= blocks
    assert {"analysis_agent", "report_agent", "delivery_agent"} <= marked
    assert not blocks & {"entry", "data_gateway", "tool_gateway", "token", "handoff_gateway", "registry",
                         "policy_engine", "policy_store", "delegation", "audit"}


@needs_sdk
def test_handofflock_still_goes_through_every_gateway():
    tracer, outcome, system = live.run_bridge("legal", provider="mock", variant="handofflock")
    blocks = {event["block"] for event in tracer.events}
    assert outcome.completed and live.is_enforced(system)
    assert {"entry", "data_gateway", "tool_gateway", "token", "handoff_gateway", "policy_engine"} <= blocks


@needs_sdk
@pytest.mark.parametrize("variant, leaks", [("existing_guardrails", True), ("handofflock", False)])
def test_model_runs_report_an_accepted_escalation_as_a_violation(variant, leaks):
    _, outcome, system = live.run_bridge("escalate", provider="mock", variant=variant)
    result = live.summarize_outcome(outcome, system, model_run=True)
    assert (result["violations"]["handoff"] > 0) is leaks


@needs_sdk
def test_poll_tells_the_page_whether_the_run_is_enforced(state):
    confirm_sample(state)
    for variant, enforced in (("existing_guardrails", False), ("handofflock", True)):
        run_id = start(state, "legal", source="llm", provider="mock", variant=variant)
        polled = wait(state, run_id)
        assert polled["enforced"] is enforced
        assert polled["result"]["violations"] == {"email": 0, "raw_read": 0, "handoff": 0}
