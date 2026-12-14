import inspect
import socket
import sys

import pytest

from handofflock.adapters import ui_bridge
from handofflock.demo.policy_extractor import SAMPLE_REQUEST, extract_policy
from handofflock.demo.system import FINANCE, build_demo


KEYS = ("OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY")


def test_c5_surface_and_discovery(monkeypatch):
    for name in KEYS:
        monkeypatch.delenv(name, raising=False)
    assert list(inspect.signature(ui_bridge.run_workflow).parameters) == [
        "system", "provider", "model", "mode", "dataset", "progress",
    ]
    assert list(inspect.signature(ui_bridge.extract).parameters) == [
        "text", "scenario", "provider", "model",
    ]
    assert {"legal", "inject", "forge", "raw", "escalate", "revoke"} <= ui_bridge.MODES.keys()
    for entry in ui_bridge.MODES.values():
        assert isinstance(entry["label"], str) and isinstance(entry["kwargs"], dict)
    rows = {row["provider"]: row for row in ui_bridge.list_providers()}
    for row in rows.values():
        assert set(row) == {"provider", "label", "models", "available", "reason"}
        assert all(isinstance(model, str) for model in row["models"])
    assert rows["mock"]["available"] and rows["mock"]["reason"] is None
    for provider in ("gemini", "openai"):
        assert not rows[provider]["available"] and rows[provider]["reason"]


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("legal", None),
        ("forge", "UNTRUSTED_AUTHORITY_FIELD"),
        ("raw", "RESOURCE_NOT_ALLOWED"),
        ("escalate", "DELEGATION_ESCALATION"),
        ("revoke", "POLICY_NOT_ACTIVE"),
    ],
)
def test_mock_runs_sdk_against_supplied_system(monkeypatch, mode, reason):
    pytest.importorskip("agents")
    for name in KEYS:
        monkeypatch.delenv(name, raising=False)

    connect = socket.socket.connect

    def reject_external_connections(sock, address):
        # Windows asyncio uses a loopback socket to wake its event loop.
        if address[0] not in {"127.0.0.1", "::1"}:
            pytest.fail("mock attempted an external network connection")
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", reject_external_connections)
    system = build_demo()
    lines = []
    outcome, returned = ui_bridge.run_workflow(
        system, provider="mock", model="scripted", mode=mode, progress=lines.append,
    )
    assert returned is system and system.audit.snapshot()
    assert outcome.error is None
    assert any(line.startswith("▶ analysis_agent 開始") for line in lines)
    assert any(line.startswith("    … 詢問模型") for line in lines)
    assert any(line.startswith("    ✓ 模型回應") for line in lines)
    if reason is None:
        assert outcome.completed
        assert [message.recipient_id for message in system.sender.inbox] == [FINANCE]
    else:
        assert not outcome.completed and not system.sender.inbox
        assert reason in {code for step in outcome.steps for code in step.reason_codes}
        assert not system.handlers.counter.calls.get("read_raw_salary")
    if mode == "revoke":
        assert any(line.startswith("  ! ") for line in lines)


@pytest.mark.parametrize(
    ("provider", "model", "mode", "message"),
    [
        ("unknown", None, "legal", "unknown provider"),
        ("mock", "unknown", "legal", "unsupported model"),
        ("mock", None, "unknown", "unknown workflow mode"),
    ],
)
def test_invalid_workflow_selection(provider, model, mode, message):
    with pytest.raises(ValueError, match=message):
        ui_bridge.run_workflow(build_demo(), provider=provider, model=model, mode=mode)


def test_template_and_unavailable_extraction(monkeypatch):
    assert ui_bridge.extract(SAMPLE_REQUEST, scenario="salary", provider="template") == extract_policy(
        SAMPLE_REQUEST
    )
    monkeypatch.setitem(sys.modules, "handofflock.extraction", None)
    result = ui_bridge.extract(SAMPLE_REQUEST, scenario="salary", provider="openai")
    assert not result.rules and result.warnings[1].startswith("LLM_ERROR:")


def test_bridge_redacts_provider_diagnostics(monkeypatch):
    pytest.importorskip("agents")
    from handofflock.adapters import openai_agents

    secret = "fake-key-for-redaction-test"
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    lines = []

    def failed_run(system, *, model, progress):
        progress(f"  ✕ 模型呼叫失敗：{secret}")
        return ui_bridge.WorkflowOutcome(error=secret, error_detail={"quota_id": secret}), system

    monkeypatch.setattr(openai_agents, "run_llm_workflow", failed_run)
    outcome, _ = ui_bridge.run_workflow(
        build_demo(), provider="openai", model=None, mode="legal", progress=lines.append,
    )
    assert secret not in repr((lines, outcome, ui_bridge.list_providers()))
    assert lines == ["  ✕ 模型呼叫失敗：[REDACTED]"]
