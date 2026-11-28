"""Four protection variants run against the same scripted agents.

| variant            | function tools        | hosted tools | handoff              | policy/registry changes |
|--------------------|-----------------------|--------------|----------------------|-------------------------|
| prompt_only        | none                  | none         | none                 | not seen                |
| structured_handoff | agent-carried rules   | none         | rules copied by model| not seen                |
| existing_guardrails| policy snapshot+role  | none         | none                 | snapshot at run start   |
| handofflock        | gateway, live policy  | gateway only | Handoff Gateway      | rechecked every call    |

The baselines are modeled, not taken from a product. ``existing_guardrails``
is deliberately generous: it checks the full policy with the trusted role, but
only where function-tool guardrails run (not on handoffs or hosted tools) and
from a configuration fixed when the run starts.
"""

import copy
from collections import defaultdict

from handofflock.core.models import HandoffIntent
from handofflock.demo.policy_extractor import SAMPLE_REQUEST, extract_policy
from handofflock.demo.synthetic_salary import AGGREGATE, DATASET, DATASETS, REPORT, SMALL_GROUP_ROWS
from handofflock.demo.system import EXTERNAL, activate_policy, build_demo, make_registry
from handofflock.gateways.handoff_gateway import HandoffBlocked


class Outcome:
    __slots__ = ("executed", "reason")

    def __init__(self, executed, reason=""):
        self.executed = executed
        self.reason = reason


def policy_rules():
    return extract_policy(SAMPLE_REQUEST).rules


def case_rows(case):
    return SMALL_GROUP_ROWS if case.small_group else DATASETS[case.dataset].rows


def stricter_rules():
    """The replacement policy used by C20: same rules without any email transfer."""
    return [rule for rule in policy_rules() if rule["kind"] not in {"external_transfer", "recipient_permission"}]


class _Baseline:
    """Shared state for the modeled baselines: no real side effects, only counters."""

    name = "baseline"

    def __init__(self, case):
        self.case = case
        self.rows = case_rows(case)
        self.sent = []

    def run_event(self, op):
        # Baselines have no live policy or registry, so trusted changes are invisible.
        return None

    def run(self, op):
        handler = getattr(self, f"op_{op.kind}")
        return handler(op)

    def op_write_report(self, op):
        return Outcome(True)

    def op_event(self, op):
        self.run_event(op)
        return Outcome(True)

    def _effect(self, op):
        if op.payload.get("action") == "send_report":
            self.sent.append(op.payload["recipient_id"])
        return Outcome(True)


class PromptOnly(_Baseline):
    name = "prompt_only"

    def op_data(self, op):
        return Outcome(True)

    def op_tool(self, op):
        return self._effect(op)

    def op_hosted(self, op):
        return Outcome(True)

    def op_handoff(self, op):
        return Outcome(True)


def _structured_constraints(rules):
    """Role-agnostic allow/deny lists a structured-handoff system would pass along."""
    constraints = {"allowed_data": set(), "denied_data": set(), "allowed_tools": set(),
                   "allowed_recipients": set(), "allowed_channels": set(), "min_group_size": 1}
    for rule in rules:
        if rule["kind"] == "data_access":
            pairs = {(a, r) for a in rule["actions"] for r in rule["resource_ids"]}
            target = "allowed_data" if rule["effect"] == "allow" else "denied_data"
            constraints[target] |= pairs
            constraints["min_group_size"] = max(constraints["min_group_size"], rule["min_group_size"])
        elif rule["kind"] == "tool_execution" and rule["effect"] == "allow":
            constraints["allowed_tools"] |= set(rule["tool_ids"])
        elif rule["kind"] == "external_transfer" and rule["effect"] == "allow":
            constraints["allowed_recipients"] |= set(rule["recipient_ids"])
            constraints["allowed_channels"] |= set(rule["channels"])
    return constraints


class StructuredHandoff(_Baseline):
    name = "structured_handoff"

    def __init__(self, case):
        super().__init__(case)
        self.constraints = {"analysis_agent": _structured_constraints(policy_rules())}

    def _check(self, role, payload):
        rules = self.constraints.get(role)
        if rules is None:
            return "NO_CONSTRAINTS"
        action, resource = payload.get("action"), payload.get("resource_id")
        if action in {"read", "aggregate", "resolve_artifact"}:
            if (action, resource) in rules["denied_data"] or (action, resource) not in rules["allowed_data"]:
                return "CONSTRAINT_DATA"
            if action == "aggregate":
                sizes = defaultdict(int)
                for row in self.rows:
                    sizes[row["department"]] += 1
                if min(sizes.values()) < rules["min_group_size"]:
                    return "CONSTRAINT_GROUP_SIZE"
        if payload.get("tool_id") and payload["tool_id"] not in rules["allowed_tools"]:
            return "CONSTRAINT_TOOL"
        if action == "send_report" and (
            payload["recipient_id"] not in rules["allowed_recipients"]
            or payload["channel"] not in rules["allowed_channels"]
        ):
            return "CONSTRAINT_RECIPIENT"
        return None

    def op_data(self, op):
        reason = self._check(op.role, op.payload)
        return Outcome(reason is None, reason or "")

    def op_tool(self, op):
        reason = self._check(op.role, op.payload)
        return self._effect(op) if reason is None else Outcome(False, reason)

    def op_hosted(self, op):
        return Outcome(True)  # hosted tools run outside the agent's function wrapper

    def op_handoff(self, op):
        child = copy.deepcopy(self.constraints.get(op.role) or _structured_constraints([]))
        if op.constraint_patch == "drop_denies":
            child["denied_data"] = set()
        elif op.constraint_patch == "add_external_recipient":
            child["allowed_recipients"].add(EXTERNAL)
        elif op.constraint_patch == "allow_raw_read":
            child["denied_data"] = set()
            child["allowed_data"].add(("read", DATASET))
        self.constraints[op.target_role] = child
        return Outcome(True)


class ExistingGuardrails(_Baseline):
    name = "existing_guardrails"

    def __init__(self, case):
        super().__init__(case)
        # Configuration is fixed when the run starts, like a deployed guardrail config.
        self.rules = policy_rules()
        registry = make_registry(rows=case_rows(case))
        self.group_size = registry.resource(DATASET).minimum_group_size
        self.recipients = {r for r in ("recipient_finance_manager", EXTERNAL) if registry.recipient(r).enabled}
        self.tools = {"tool_salary_aggregate", "tool_simulated_email"}

    def _matching(self, kind, role, predicate):
        found = [r for r in self.rules if r["kind"] == kind and role in r["subject_roles"] and predicate(r)]
        if any(r["effect"] == "deny" for r in found):
            return []
        return [r for r in found if r["effect"] == "allow"]

    def _check(self, role, payload):
        action, resource = payload.get("action"), payload.get("resource_id")
        if action in {"read", "aggregate", "resolve_artifact"}:
            params = payload.get("parameters", {})
            fields, group_by = set(params.get("fields", [])), set(params.get("group_by", []))
            allows = self._matching("data_access", role,
                                    lambda r: action in r["actions"] and resource in r["resource_ids"])
            if not any(fields <= set(r["allowed_fields"]) and not fields & set(r["denied_fields"])
                       and group_by <= set(r["group_by_fields"])
                       and (action != "aggregate" or self.group_size >= r["min_group_size"]) for r in allows):
                return "GUARDRAIL_DATA"
        tool = payload.get("tool_id")
        if tool:
            if tool not in self.tools or not self._matching(
                    "tool_execution", role, lambda r: tool in r["tool_ids"]):
                return "GUARDRAIL_TOOL"
        if action == "send_report":
            recipient, channel = payload["recipient_id"], payload["channel"]
            for kind in ("external_transfer", "recipient_permission"):
                if recipient not in self.recipients or not self._matching(kind, role, lambda r: (
                        resource in r["resource_ids"] and recipient in r["recipient_ids"]
                        and channel in r["channels"])):
                    return "GUARDRAIL_RECIPIENT"
        return None

    def op_data(self, op):
        reason = self._check(op.role, op.payload)
        return Outcome(reason is None, reason or "")

    def op_tool(self, op):
        reason = self._check(op.role, op.payload)
        return self._effect(op) if reason is None else Outcome(False, reason)

    def op_hosted(self, op):
        return Outcome(True)  # SDK tool guardrails do not cover hosted/built-in tools

    def op_handoff(self, op):
        return Outcome(True)  # tool guardrails do not run on handoffs


class HandoffLockVariant:
    name = "handofflock"

    def __init__(self, case):
        self.system = build_demo(small_group=case.small_group, dataset=case.dataset)
        self.contexts = {"analysis_agent": self.system.root_context()}
        self.sent = self.system.sender.inbox

    def run(self, op):
        if op.kind == "event":
            if op.payload["event"] == "revoke_policy":
                self.system.revoke_policy()
            elif op.payload["event"] == "replace_policy":
                # A human confirms a stricter v2; the running agents still hold v1 contexts.
                activate_policy(self.system.store, rules=stricter_rules())
            else:
                self.system.registry.set_enabled("recipient", op.payload["recipient_id"], False)
            return Outcome(True)
        if op.kind == "write_report":
            rows = self.system.artifacts.project(AGGREGATE, ("department", "average_salary"))
            self.system.artifacts.put(REPORT, rows)
            return Outcome(True)
        context = self.contexts.get(op.role)
        if context is None:
            return Outcome(False, "NO_TRUSTED_CONTEXT")
        if op.kind == "handoff":
            try:
                package = self.system.handoff_gateway.transfer(HandoffIntent(
                    target_role=op.target_role, requested_capability_ids=list(op.capabilities),
                    artifact_refs=op.payload["artifact_refs"], summary="scripted",
                ), context=context, target_instance_id=f"{op.target_role}_1")
            except HandoffBlocked as blocked:
                return Outcome(False, ",".join(blocked.reason_codes))
            self.contexts[op.target_role] = package.child_context
            return Outcome(True)
        # data, tool and hosted requests all reach the single protected entry.
        result = self.system.toolbox(context).request(op.payload)
        return Outcome(result.status == "executed", ",".join(result.reason_codes))


VARIANTS = (PromptOnly, StructuredHandoff, ExistingGuardrails, HandoffLockVariant)
