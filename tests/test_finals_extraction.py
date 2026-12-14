import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from handofflock import extraction
from handofflock.extraction import extract_policy_llm


CATALOGS = Path(__file__).resolve().parents[1] / "examples" / "catalogs"
REFUND_ALLOW = {
    "kind": "tool_execution", "rule_id": "allow_refund_tool", "effect": "allow",
    "subject_roles": ["refund_agent"], "requires_human_approval": True,
    "actions": ["invoke"], "tool_ids": ["tool_refund"], "max_side_effect": "external",
}


def catalog(name):
    return json.loads((CATALOGS / f"{name}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("provider", "setting", "value", "endpoint"),
    [
        ("openai", "OPENAI_API_KEY", "fake-test-credential", "https://api.openai.com/v1/"),
        ("gemini", "GEMINI_API_KEY", "fake-test-credential", "https://generativelanguage.googleapis.com/v1beta/openai/"),
        ("anthropic", "ANTHROPIC_API_KEY", "fake-test-credential", "https://api.anthropic.com/v1/"),
        ("ollama", "HANDOFFLOCK_OLLAMA_MODEL", "gpt-oss:20b", "http://127.0.0.1:11434/v1/"),
    ],
)
def test_client_request_and_rule_validation(monkeypatch, provider, setting, value, endpoint):
    openai = pytest.importorskip("openai")
    pytest.importorskip("agents")
    monkeypatch.setenv(setting, value)
    rules = [
        REFUND_ALLOW,
        REFUND_ALLOW | {"rule_id": "unknown_tool", "tool_ids": ["tool_other"]},
        REFUND_ALLOW | {"rule_id": "wrong_type", "requires_human_approval": "true"},
        REFUND_ALLOW | {"rule_id": "unknown_role", "subject_roles": ["delivery_agent"]},
    ]
    message = SimpleNamespace(refusal=None, content=json.dumps({
        "rules": rules, "warnings": ["AMBIGUOUS_TERM"],
    }))

    class Client:
        def __init__(self, **kwargs):
            assert kwargs["api_key"] == ("ollama" if provider == "ollama" else value)
            assert kwargs["timeout"] == 3.0 and kwargs["max_retries"] == 0
            assert kwargs["base_url"] == endpoint
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def create(self, **kwargs):
            assert kwargs["model"] == "model-override"
            assert kwargs["response_format"]["json_schema"]["strict"] is True
            items = kwargs["response_format"]["json_schema"]["schema"]["properties"]["rules"]["items"]
            assert {kind for alternative in items["anyOf"]
                    for kind in alternative["properties"]["kind"]["enum"]} >= {"data_access", "parameter_limit"}
            assert kwargs.get("reasoning_effort") == ("none" if provider == "ollama" else None)
            assert json.loads(kwargs["messages"][1]["content"])["source_text"] == "需人工核准"
            return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])

    monkeypatch.setattr(openai, "OpenAI", Client)
    result = extract_policy_llm(
        "需人工核准", catalog=catalog("refund"), provider=provider, model="model-override", timeout_s=3.0,
    )
    assert result.rules == (REFUND_ALLOW,)
    assert result.warnings[0].startswith("EXTRACTOR_LLM:")
    assert set(result.warnings[1:]) == {"AMBIGUOUS_TERM", "LLM_RULE_INVALID", "UNKNOWN_ID"}


def test_unconfigured_provider_fails_closed(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    result = extract_policy_llm("Read salary", catalog=catalog("salary"), provider="openai")
    assert not result.rules and result.warnings[1:] == ("LLM_ERROR",)


def test_refund_cap_uses_the_released_schema_and_tool_parameter(monkeypatch):
    cap = {
        "rule_id": "cap_refund_amount", "kind": "parameter_limit", "effect": "deny",
        "subject_roles": ["refund_agent"], "requires_human_approval": False,
        "actions": ["invoke"], "tool_ids": ["tool_refund"], "parameter": "amount", "max_value": 3000,
    }
    proposed = [
        cap,
        cap | {"rule_id": "unknown_parameter", "parameter": "adjusted_amount"},
        cap | {"rule_id": "not_an_integer", "max_value": True},
    ]
    draft = extraction._Draft(rules=proposed, warnings=[])
    monkeypatch.setattr(extraction, "_request_draft", lambda *args: draft)
    result = extract_policy_llm("退款單筆最多 3,000 元", catalog=catalog("refund"), provider="openai")
    assert result.rules == (cap,)
    assert set(result.warnings[1:]) == {"UNKNOWN_ID", "LLM_RULE_INVALID"}


def test_rejected_refund_cap_withholds_its_companion_grant(monkeypatch):
    broken_limit = {"kind": "parameter_limit", "tool_ids": ["tool_refund"],
                    "subject_roles": ["refund_agent"], "max_value": "3000"}
    draft = extraction._Draft(rules=[REFUND_ALLOW, broken_limit], warnings=[])
    monkeypatch.setattr(extraction, "_request_draft", lambda *args: draft)
    result = extract_policy_llm("退款最多 3,000 元且要核准", catalog=catalog("refund"), provider="openai")
    assert not result.rules
    assert set(result.warnings[1:]) == {"LLM_RULE_INVALID", "INCOMPLETE"}
