import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import TypeAdapter, ValidationError

from handofflock.core.models import (
    ActionIntent,
    HandoffDecision,
    HandoffIntent,
    PolicyDecision,
    PolicyDocument,
    TrustedExecutionContext,
)


ROOT = Path(__file__).resolve().parents[1]


def read_json(relative_path):
    return json.loads((ROOT / relative_path).read_text(encoding="utf-8"))


@pytest.fixture
def policy_contract():
    schema = read_json("schemas/policy.schema.json")
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    return validator, read_json("examples/active-policy.json")


def test_active_policy_passes_both_validators(policy_contract):
    validator, policy = policy_contract
    validator.validate(policy)
    assert PolicyDocument.model_validate(policy).model_dump(mode="json") == policy


@pytest.mark.parametrize("location", ["policy", "rule", "activation"])
def test_unknown_policy_fields_fail_both_validators(policy_contract, location):
    validator, policy = policy_contract
    target = {"policy": policy, "rule": policy["rules"][0], "activation": policy["activation"]}
    target[location]["unknown_field"] = True
    assert not validator.is_valid(policy)
    with pytest.raises(ValidationError):
        PolicyDocument.model_validate(policy)


def test_active_policy_requires_human_approval(policy_contract):
    validator, policy = policy_contract
    policy["activation"]["approved_by"]["principal_type"] = "service"
    assert not validator.is_valid(policy)
    with pytest.raises(ValidationError):
        PolicyDocument.model_validate(policy)


@pytest.mark.parametrize(
    ("method", "intent_model", "result_model"),
    [
        ("evaluate_action", ActionIntent, PolicyDecision),
        ("validate_handoff", HandoffIntent, HandoffDecision),
    ],
)
@pytest.mark.parametrize("verdict", ["allow", "deny"])
def test_check_examples_match_public_types(method, intent_model, result_model, verdict):
    examples = read_json("examples/check-io.json")[method]
    TrustedExecutionContext.model_validate(examples["context"])
    example = examples[verdict]
    intent_model.model_validate(example["intent"])
    assert TypeAdapter(result_model).validate_python(example["result"]).decision == verdict


@pytest.mark.parametrize(
    ("method", "intent_model"),
    [("evaluate_action", ActionIntent), ("validate_handoff", HandoffIntent)],
)
@pytest.mark.parametrize(
    "authority_field",
    ["subject", "agent_id", "role", "principal", "approved_by", "policy_version", "context"],
)
def test_agent_cannot_supply_authority_fields(method, intent_model, authority_field):
    examples = read_json("examples/check-io.json")[method]
    assert authority_field not in intent_model.model_fields
    payload = dict(examples["allow"]["intent"], **{authority_field: "fake_value"})
    with pytest.raises(ValidationError) as error:
        intent_model.model_validate(payload)
    assert error.value.errors()[0]["type"] == "extra_forbidden"


def test_denied_handoff_cannot_carry_forwarded_artifacts():
    with pytest.raises(ValidationError):
        TypeAdapter(HandoffDecision).validate_python(
            {
                "decision": "deny",
                "reason_codes": ["DELEGATION_ESCALATION"],
                "forwarded_artifacts": ["artifact_department_aggregate"],
            }
        )
