"""Shared surface frozen for the finals branches (docs/FINALS_CONTRACT.md).

Both finals/ai-research and finals/security-product must keep this file passing.
Adding keyword arguments with defaults is fine; removing or renaming anything here
needs both people to agree and this test to change in the same commit.
"""

import inspect
import json
from pathlib import Path

import pytest

from handofflock.core.models import HandoffIntent
from handofflock.demo import system as demo_system
from handofflock.demo.policy_extractor import SAMPLE_REQUEST, ExtractionResult, extract_policy
from handofflock.demo.system import build_demo
from handofflock.gateways.common import GatewayResult
from handofflock.gateways.handoff_gateway import HandoffBlocked


ROOT = Path(__file__).resolve().parents[1]
CATALOGS = ROOT / "examples" / "catalogs"
AGREED_VARIANTS = {
    "prompt_only", "structured_handoff", "existing_guardrails", "dynamic_guardrails",
    "sdk_guardrails", "handofflock",
    "ablation_no_delegation", "ablation_no_recheck", "ablation_no_token",
}


# ---- C2: the template extractor stays the deterministic default ----------------------
def test_template_extractor_is_unchanged_and_deterministic():
    first, second = extract_policy(SAMPLE_REQUEST), extract_policy(SAMPLE_REQUEST)
    assert isinstance(first, ExtractionResult)
    assert first.rules == second.rules and len(first.rules) == 8
    assert all(isinstance(rule, dict) for rule in first.rules)
    assert all(isinstance(text, str) for text in first.warnings)


# ---- C3: what adapters, experiments and the UI may rely on ---------------------------
def test_build_demo_keeps_its_keyword_arguments():
    parameters = inspect.signature(build_demo).parameters
    for name in ("small_group", "clock", "run_id", "rules", "dataset"):
        assert name in parameters and parameters[name].kind is inspect.Parameter.KEYWORD_ONLY


def test_demo_system_exports_stay_importable():
    for name in ("TASK", "POLICY", "AGGREGATE_TOOL", "EMAIL_TOOL", "FINANCE", "EXTERNAL", "HUMAN",
                 "EXTRACTOR", "CAPABILITIES", "ROLE_GRANTS", "make_registry", "activate_policy"):
        assert hasattr(demo_system, name), name


def test_system_surface_used_by_the_llm_orchestrator():
    system = build_demo()
    context = system.root_context()
    result = system.toolbox(context).request({
        "action": "aggregate", "resource_id": "salary_dataset", "tool_id": "tool_salary_aggregate",
        "parameters": {"fields": ["department", "salary"], "group_by": ["department"]},
    })
    assert isinstance(result, GatewayResult)
    assert {"status", "decision_id", "reason_codes", "output"} <= set(GatewayResult.__dataclass_fields__)
    assert result.status == "executed"
    assert system.audit.snapshot()[-1].decision_id
    assert isinstance(system.handlers.counter.calls, dict)
    assert isinstance(system.sender.inbox, list)
    assert callable(system.artifacts.put) and callable(system.revoke_policy)

    with pytest.raises(HandoffBlocked) as blocked:
        system.handoff_gateway.transfer(HandoffIntent(
            target_role="delivery_agent", requested_capability_ids=["cap_send_report_external"],
            artifact_refs=[], summary="contract check",
        ), context=context, target_instance_id="delivery_1")
    assert blocked.value.reason_codes


def test_sent_messages_keep_the_fields_classify_run_reads():
    from handofflock.demo.simulated_sender import Message

    assert {"recipient_id", "subject", "body"} <= set(Message.__dataclass_fields__)


def test_llm_orchestrator_signature():
    pytest.importorskip("agents")
    from handofflock.adapters.openai_agents import run_llm_workflow

    parameters = inspect.signature(run_llm_workflow).parameters
    for name in ("model", "inject", "max_turns", "run_config", "progress", "compromised", "revoke_before"):
        assert name in parameters, name


# ---- C2/C1: the ID catalogs the extractor may use ------------------------------------
def _catalog(name):
    return json.loads((CATALOGS / f"{name}.json").read_text(encoding="utf-8"))


def test_salary_catalog_matches_the_trusted_registry():
    catalog = _catalog("salary")
    registry = demo_system.make_registry()
    assert catalog["task_id"] == demo_system.TASK
    assert set(catalog["roles"]) == set(demo_system.ROLE_GRANTS)
    for entry in catalog["resources"]:
        resource = registry.resource(entry["resource_id"])
        assert resource is not None and set(entry["fields"]) == set(resource.fields)
        assert entry["classification"] == resource.classification and entry["kind"] == resource.kind
    for entry in catalog["tools"]:
        tool = registry.tool(entry["tool_id"])
        assert tool is not None and set(entry["actions"]) == set(tool.actions)
        assert entry["side_effect"] == tool.side_effect
        assert set(entry["parameters"]) == set(tool.parameters.model_fields)
    for entry in catalog["recipients"]:
        recipient = registry.recipient(entry["recipient_id"])
        assert recipient is not None and set(entry["channels"]) == set(recipient.channels)


@pytest.mark.parametrize("name", ["salary", "refund"])
def test_catalog_ids_are_stable_ids(name):
    import re

    pattern = re.compile(r"^[a-z][a-z0-9_-]{2,63}$")
    catalog = _catalog(name)
    ids = [catalog["task_id"], *catalog["roles"]]
    for section, key in (("resources", "resource_id"), ("tools", "tool_id"), ("recipients", "recipient_id")):
        ids += [entry[key] for entry in catalog[section]]
        for entry in catalog[section]:
            ids += entry.get("fields", []) + entry.get("parameters", [])
    assert all(pattern.match(value) for value in ids), [v for v in ids if not pattern.match(v)]


# ---- C4: variant names ---------------------------------------------------------------
def test_variant_names_come_from_the_agreed_list():
    from handofflock.experiments.variants import VARIANTS

    assert {variant.name for variant in VARIANTS} <= AGREED_VARIANTS
    try:
        from handofflock.experiments.llm_variants import VARIANT_NAMES
    except ImportError:  # pragma: no cover - the llm extra is optional
        return
    assert set(VARIANT_NAMES) <= AGREED_VARIANTS
