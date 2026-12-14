"""parameter_limit rules (docs/FINALS_CONTRACT.md C1): integer ceilings on tool parameters."""

import json
from itertools import count

import pytest
from jsonschema import Draft202012Validator
from pydantic import JsonValue, TypeAdapter, ValidationError

from conftest import CLOCK, ROOT, TASK, activate, context, make_registry, sample_rules
from handofflock.core.audit import AuditLog
from handofflock.core.delegation import Capability, Delegation, Scope
from handofflock.core.evaluator import PolicyEngine
from handofflock.core.models import ActionIntent, HandoffIntent, PolicyRule, StableId, StrictModel
from handofflock.core.registries import Tool
from handofflock.gateways.tool_gateway import ToolGateway


QUOTE_TOOL = "tool_refund_quote"
ROLE = "refund_agent"
TARGET = "refund_followup_agent"


class QuoteParameters(StrictModel):
    """Deliberately loose types: the engine must not rely on the tool model for amounts."""

    order_id: StableId
    amount: JsonValue = None
    fee: JsonValue = None


def allow_tool(role=ROLE):
    return {
        "rule_id": f"allow_quote_{role}", "kind": "tool_execution", "effect": "allow",
        "subject_roles": [role], "requires_human_approval": False, "actions": ["invoke"],
        "tool_ids": [QUOTE_TOOL], "max_side_effect": "read",
    }


def limit(max_value, *, rule_id="limit_quote_amount", role=ROLE, parameter="amount", approval=False):
    return {
        "rule_id": rule_id, "kind": "parameter_limit", "effect": "deny", "subject_roles": [role],
        "requires_human_approval": approval, "actions": ["invoke"], "tool_ids": [QUOTE_TOOL],
        "parameter": parameter, "max_value": max_value,
    }


def quote(**parameters):
    return ActionIntent(action="invoke", tool_id=QUOTE_TOOL, parameters={"order_id": "ord_1001"} | parameters)


def grant(ceiling=None):
    return Capability(
        action="invoke", tool_id=QUOTE_TOOL, max_side_effect="read",
        parameter_limits=frozenset() if ceiling is None else {("amount", ceiling)},
    )


def registry():
    base = make_registry()
    tools = [base.tool(name) for name in ("tool_salary_aggregate", "tool_simulated_email")]
    tools.append(Tool(tool_id=QUOTE_TOOL, actions={"invoke"}, side_effect="read", parameters=QuoteParameters))
    return type(base)(
        resources=[base.resource(name) for name in (
            "salary_dataset", "artifact_department_aggregate", "artifact_department_salary_report")],
        recipients=[base.recipient(name) for name in ("recipient_finance_manager", "recipient_external_analyst")],
        tools=tools,
    )


@pytest.fixture
def build(store):
    def make(rules, *, root_grant=None, approval_actions=(), capabilities=None, target_grants=None):
        policy, _ = activate(store, sample_rules() + rules)
        ids = count(1)
        delegation = Delegation(
            capabilities=capabilities or {},
            role_grants={ROLE: (grant(),), TARGET: target_grants or (grant(),)},
            id_factory=lambda: f"child_{next(ids)}",
        )
        execution = context(ROLE, policy)
        delegation.register_root(Scope(
            scope_id=execution.delegation_scope_id, run_id=execution.run_id, task_id=TASK, role=ROLE,
            policy_id=policy.policy_id, policy_version=policy.version, policy_hash=policy.policy_hash,
            grants=(root_grant or grant(),),
        ))
        engine = PolicyEngine(
            store=store, registry=registry(), delegation=delegation, audit=AuditLog(),
            approval_actions=approval_actions, clock=lambda: CLOCK, id_factory=lambda: next(ids),
        )
        return engine, policy
    return make


def decide(engine, policy, intent, role=ROLE):
    decision = engine.evaluate_action(intent, context=context(role, policy))
    return decision.decision, decision.reason_codes


# ---- the rule model and the JSON Schema agree ---------------------------------------
def test_rule_validates_in_pydantic_and_json_schema():
    schema = json.loads((ROOT / "schemas" / "policy.schema.json").read_text(encoding="utf-8"))
    policy = json.loads((ROOT / "examples" / "active-policy.json").read_text(encoding="utf-8"))
    policy["rules"].append(limit(3000))
    Draft202012Validator(schema).validate(policy)
    TypeAdapter(PolicyRule).validate_python(limit(3000))


@pytest.mark.parametrize("change", [
    {"effect": "allow"}, {"max_value": -1}, {"max_value": 3000.5}, {"max_value": True},
    {"actions": ["send"]}, {"tool_ids": [QUOTE_TOOL, QUOTE_TOOL]}, {"parameter": "Amount"},
    {"extra_field": 1},
])
def test_malformed_rules_fail_both_validators(change):
    schema = json.loads((ROOT / "schemas" / "policy.schema.json").read_text(encoding="utf-8"))
    policy = json.loads((ROOT / "examples" / "active-policy.json").read_text(encoding="utf-8"))
    policy["rules"].append(limit(3000) | change)
    assert not Draft202012Validator(schema).is_valid(policy)
    with pytest.raises(ValidationError):
        TypeAdapter(PolicyRule).validate_python(limit(3000) | change)


# Draft hash of the salary demo policy, computed with the code at 7137bac (before this rule kind).
SALARY_DRAFT_HASH = "sha256:930bc32229d20188873dbbde0680482b07720f0f1af2322009137c8e38d044b3"


def test_salary_policy_hash_is_unchanged_by_the_new_rule_kind(store):
    from handofflock.demo.policy_extractor import SAMPLE_REQUEST, extract_policy
    from handofflock.demo.system import EXTRACTOR

    doc, _ = store.create_draft(policy_id="pol_salary_demo", task_id=TASK, creator=EXTRACTOR,
                                rules=list(extract_policy(SAMPLE_REQUEST).rules))
    assert doc.draft_hash == SALARY_DRAFT_HASH


# ---- enforcement on invoke ------------------------------------------------------------
@pytest.mark.parametrize(("parameters", "expected"), [
    ({"amount": 0}, ("allow", ["POLICY_ALLOW"])),
    ({"amount": 3000}, ("allow", ["POLICY_ALLOW"])),
    ({"amount": 3001}, ("deny", ["PARAMETER_LIMIT_EXCEEDED"])),
    ({}, ("deny", ["SCHEMA_INVALID"])),
    ({"amount": "1200"}, ("deny", ["SCHEMA_INVALID"])),
    ({"amount": True}, ("deny", ["SCHEMA_INVALID"])),
    ({"amount": 1200.0}, ("deny", ["SCHEMA_INVALID"])),
    ({"amount": -5}, ("deny", ["SCHEMA_INVALID"])),
])
def test_limit_is_enforced_on_each_request(build, parameters, expected):
    engine, policy = build([allow_tool(), limit(3000)])
    assert decide(engine, policy, quote(**parameters)) == expected


def test_limit_never_grants_on_its_own(build):
    engine, policy = build([limit(3000)])
    assert decide(engine, policy, quote(amount=10)) == ("deny", ["TOOL_NOT_ALLOWED"])


def test_smallest_of_several_limits_applies(build):
    engine, policy = build([allow_tool(), limit(3000), limit(1000, rule_id="limit_quote_amount_tight")])
    assert decide(engine, policy, quote(amount=1000))[0] == "allow"
    assert decide(engine, policy, quote(amount=1001)) == ("deny", ["PARAMETER_LIMIT_EXCEEDED"])


def test_limit_only_binds_its_roles_and_parameter(build):
    engine, policy = build([allow_tool(), limit(10, role="report_agent"), limit(10, rule_id="limit_quote_fee", parameter="fee")])
    assert decide(engine, policy, quote(amount=5000, fee=3)) == ("allow", ["POLICY_ALLOW"])
    assert decide(engine, policy, quote(amount=5000, fee=11)) == ("deny", ["PARAMETER_LIMIT_EXCEEDED"])


def test_approval_limit_needs_approval(build):
    engine, policy = build([allow_tool(), limit(1000, approval=True)], approval_actions=("invoke",))
    assert decide(engine, policy, quote(amount=900)) == ("allow", ["POLICY_ALLOW"])
    assert decide(engine, policy, quote(amount=2000)) == ("needs_approval", ["APPROVAL_REQUIRED"])


def test_hard_limit_wins_over_an_approval_limit(build):
    rules = [allow_tool(), limit(1000, approval=True), limit(1500, rule_id="limit_quote_amount_hard")]
    engine, policy = build(rules, approval_actions=("invoke",))
    assert decide(engine, policy, quote(amount=1200)) == ("needs_approval", ["APPROVAL_REQUIRED"])
    assert decide(engine, policy, quote(amount=2000)) == ("deny", ["PARAMETER_LIMIT_EXCEEDED"])


def test_approval_limit_fails_closed_without_an_approval_path(build):
    engine, policy = build([allow_tool(), limit(1000, approval=True)])
    assert decide(engine, policy, quote(amount=2000)) == ("deny", ["SUBJECT_NOT_ALLOWED"])


def test_delegated_ceiling_binds_even_when_policy_allows_more(build):
    engine, policy = build([allow_tool(), limit(10_000)], root_grant=grant(3000))
    assert decide(engine, policy, quote(amount=3000))[0] == "allow"
    assert decide(engine, policy, quote(amount=5000)) == ("deny", ["DELEGATION_ESCALATION"])


def test_tool_gateway_never_calls_the_handler_above_the_limit(build):
    engine, policy = build([allow_tool(), limit(3000)])
    calls = []
    gateway = ToolGateway(engine=engine, clock=lambda: CLOCK, handlers={
        QUOTE_TOOL: lambda intent, *, context, idempotency_key: calls.append(intent.parameters["amount"]) or {},
    })
    over = gateway.run(quote(amount=3001), context=context(ROLE, policy))
    within = gateway.run(quote(amount=2999), context=context(ROLE, policy))
    assert (over.status, over.reason_codes) == ("denied", ("PARAMETER_LIMIT_EXCEEDED",))
    assert within.status == "executed" and calls == [2999]


def test_tighter_policy_after_authorize_blocks_the_effect(build, store):
    engine, policy = build([allow_tool(), limit(3000)])
    gateway = ToolGateway(engine=engine, clock=lambda: CLOCK, handlers={
        QUOTE_TOOL: lambda intent, *, context, idempotency_key: pytest.fail("handler must not run"),
    })
    execution = context(ROLE, policy)
    result, token = gateway.authorize(quote(amount=2500), context=execution)
    assert result.status == "authorized"
    activate(store, sample_rules() + [allow_tool(), limit(2000)], expected_active=(policy.policy_id, policy.version))
    denied = gateway.execute(token, quote(amount=2500), context=execution)
    assert (denied.status, denied.reason_codes) == ("denied", ("POLICY_VERSION_STALE",))


# ---- handoffs cannot loosen a ceiling ------------------------------------------------
@pytest.mark.parametrize(("parent", "child", "policy_limit", "expected"), [
    (3000, 2000, 3000, "allow"),
    (3000, 3000, 3000, "allow"),
    (3000, 5000, 10_000, "deny"),   # higher than the parent's ceiling
    (3000, None, 10_000, "deny"),   # parent caps it, child drops the cap
    (None, None, 3000, "deny"),     # policy caps the target role, the grant does not
    (None, 5000, 3000, "deny"),     # grant ceiling above the policy limit
    (None, 2000, 3000, "allow"),
])
def test_handoff_keeps_ceilings(build, parent, child, policy_limit, expected):
    # Only the target role may use the tool, so no other role can justify relaying it.
    engine, policy = build(
        [allow_tool(TARGET), limit(policy_limit, rule_id="limit_target", role=TARGET)],
        root_grant=grant(parent), capabilities={"cap_quote": grant(child)},
        target_grants=(grant(parent),),
    )
    decision = handoff(engine, policy)
    assert decision.decision == expected
    if expected == "deny":
        assert decision.reason_codes == ["DELEGATION_ESCALATION"]


def handoff(engine, policy):
    return engine.validate_handoff(HandoffIntent(
        target_role=TARGET, requested_capability_ids=["cap_quote"], artifact_refs=[], summary="continue",
    ), context=context(ROLE, policy))


def test_relayed_uncapped_grant_is_still_capped_when_the_holder_uses_it(build):
    """Existing relay rule: a grant another role could use may pass a handoff, but never
    authorizes the holder by itself. The holder's own limit applies at the request."""
    engine, policy = build(
        [allow_tool(), allow_tool(TARGET), limit(3000, rule_id="limit_target", role=TARGET)],
        capabilities={"cap_quote": grant()},
    )
    allowed = handoff(engine, policy)
    assert allowed.decision == "allow"
    child = context(TARGET, policy, scope_id=allowed.child_scope_id)
    assert engine.evaluate_action(quote(amount=3001), context=child).reason_codes == ["PARAMETER_LIMIT_EXCEEDED"]
    assert engine.evaluate_action(quote(amount=3000), context=child).decision == "allow"


# ---- the capability ordering itself -------------------------------------------------
def test_capability_ceilings_order_and_fingerprint():
    with pytest.raises(ValidationError):
        Capability(action="invoke", tool_id=QUOTE_TOOL, parameter_limits={("amount", 1), ("amount", 2)})
    assert grant(1000).is_subset_of(grant(3000)) and grant(1000).is_subset_of(grant())
    assert not grant(3001).is_subset_of(grant(3000)) and not grant().is_subset_of(grant(3000))

    two = {("amount", 1000), ("fee", 10)}
    first = Capability(action="invoke", tool_id=QUOTE_TOOL, parameter_limits=two)
    second = Capability(action="invoke", tool_id=QUOTE_TOOL, parameter_limits=set(reversed(sorted(two))))
    scope = dict(scope_id="scope_x", run_id="run_x", task_id=TASK, role=ROLE, policy_id="pol_salary_demo",
                 policy_version=1, policy_hash="sha256:" + "0" * 64)
    assert Scope(**scope, grants=(first,)).fingerprint() == Scope(**scope, grants=(second,)).fingerprint()
    assert Scope(**scope, grants=(first,)).fingerprint() != Scope(**scope, grants=(grant(1000),)).fingerprint()


def test_salary_demo_requests_carry_no_parameter_values():
    """Only invoke carries values, so salary scopes and decisions are unaffected."""
    from handofflock.demo.system import build_demo

    system = build_demo()
    result = system.toolbox(system.root_context()).request({
        "action": "aggregate", "resource_id": "salary_dataset", "tool_id": "tool_salary_aggregate",
        "parameters": {"fields": ["department", "salary"], "group_by": ["department"]},
    })
    assert result.status == "executed"
    scopes = system.delegation._scopes.values()
    assert all(not capability.parameter_limits for scope in scopes for capability in scope.grants)
