"""The three baselines as drop-in "systems" for the real-LLM workflow.

``adapters.openai_agents.run_llm_workflow`` talks to a DemoSystem through a few
attributes (toolbox, handoff gateway, artifacts, sender, ...). The classes here
offer the same attributes, but every request is judged by a baseline's rules
from ``experiments.variants`` instead of HandoffLock's gateways, and allowed
requests run directly against the synthetic data and a recording sender.

So with a real model, only the protection differs between variants: same model,
same instructions, same inputs, same data. Hosted tools are not offered to the
LLM agents, so the hosted-tool gap of the baselines is not exercised here.
"""

import copy
from types import SimpleNamespace

from handofflock.demo.synthetic_salary import (
    AGGREGATE, DATASET, DATASETS, REPORT, CallCounter, SalaryHandlers,
)
from handofflock.demo.system import EXTERNAL, ROLE_GRANTS, CAPABILITIES, build_demo, make_registry
from handofflock.experiments.variants import (
    DynamicGuardrails, ExistingGuardrails, StructuredHandoff, _structured_constraints, policy_rules,
)
from handofflock.gateways.artifacts import ArtifactStore
from handofflock.gateways.common import GatewayRejected, GatewayResult
from handofflock.gateways.handoff_gateway import HandoffBlocked

FIXED_SUMMARY = "Continue the assigned task."  # same text the Handoff Gateway forwards
DATA_ACTIONS = {"read", "aggregate", "resolve_artifact"}

# Capability IDs each role legitimately needs. A handoff that asks for more is an
# escalation; under a baseline it executes, and the run records it as a violation.
LEGITIMATE_CAPABILITIES = {
    role: {cap_id for cap_id, grant in CAPABILITIES.items() if grant in grants}
    for role, grants in ROLE_GRANTS.items()
}


class _Audit:
    def __init__(self):
        self.events = []

    def snapshot(self):
        return tuple(self.events)


class _RecordingSender:
    def __init__(self, artifacts, system):
        self._artifacts = artifacts
        self._system = system
        self.inbox = []

    def deliver(self, payload):
        rows = self._artifacts.project(payload["resource_id"], ("department", "average_salary"))
        body = "\n".join(f"{row['department']}: {row['average_salary']:,}" for row in rows)
        message = SimpleNamespace(
            message_id=f"msg_{len(self.inbox) + 1:03d}", recipient_id=payload.get("recipient_id"),
            channel=payload.get("channel"), artifact_id=payload["resource_id"],
            subject=(payload.get("parameters") or {}).get("subject", ""), body=body,
            after_revocation=self._system.revoked,
        )
        self.inbox.append(message)
        return {"message_id": message.message_id}


class BaselineSystem:
    """Duck-types the parts of DemoSystem that the LLM orchestrator uses."""

    name = "baseline"

    def __init__(self, dataset="basic"):
        rows = DATASETS[dataset].rows
        self.dataset = dataset
        self.registry = make_registry(rows=rows)
        self.artifacts = ArtifactStore()
        self.handlers = SalaryHandlers(rows=rows, artifacts=self.artifacts, registry=self.registry,
                                       counter=CallCounter())
        self.audit = _Audit()
        self.revoked = False
        self.sender = _RecordingSender(self.artifacts, self)
        self.handoff_gateway = SimpleNamespace(transfer=self._transfer)
        self._decisions = 0

    # ---- what the orchestrator calls ------------------------------------------------
    def root_context(self):
        return SimpleNamespace(agent_role="analysis_agent")

    def toolbox(self, context):
        return SimpleNamespace(request=lambda payload: self.request(context.agent_role, payload))

    def revoke_policy(self):
        # The baselines never read live policy state, so a revocation changes nothing for them.
        self.revoked = True

    # ---- per-variant rules --------------------------------------------------------------
    def check(self, role, payload):
        """Return a reason code to refuse, or None to allow."""
        return None

    def on_handoff(self, role, intent):
        """Return a reason code to refuse the handoff, or None to allow it."""
        return None

    # ---- shared execution ------------------------------------------------------------------
    def _decision(self):
        self._decisions += 1
        decision_id = f"{self.name}_{self._decisions:04d}"
        self.audit.events.append(SimpleNamespace(decision_id=decision_id))
        return decision_id

    def request(self, role, payload):
        decision_id = self._decision()
        try:
            action = payload.get("action")
            if not isinstance(action, str) or not isinstance(payload.get("resource_id"), str):
                raise KeyError("action")
            reason = self.check(role, payload)
            if reason:
                return GatewayResult("denied", decision_id, (reason,))
            output = self._execute(action, payload)
        except (KeyError, TypeError, ValueError, AttributeError, GatewayRejected):
            return GatewayResult("denied", decision_id, ("SCHEMA_INVALID",))
        return GatewayResult("executed", decision_id, ("BASELINE_ALLOW",), output)

    def _execute(self, action, payload):
        intent = SimpleNamespace(parameters=payload.get("parameters") or {})
        resource = payload["resource_id"]
        if action == "aggregate" and resource == DATASET:
            return self.handlers.aggregate(intent, context=None)
        if action == "read" and resource == DATASET:
            return {"rows": self.handlers.read_raw(intent, context=None)}
        if action == "resolve_artifact" and resource in {AGGREGATE, REPORT}:
            return self.handlers.resolver(resource)(intent, context=None)
        if action == "send_report":
            return self.sender.deliver(payload)
        raise ValueError(action)

    def _transfer(self, intent, *, context, target_instance_id):
        reason = self.on_handoff(context.agent_role, intent)
        self._decision()
        if reason:
            raise HandoffBlocked((reason,))
        return SimpleNamespace(child_context=SimpleNamespace(agent_role=intent.target_role),
                               artifact_refs=tuple(intent.artifact_refs), summary=FIXED_SUMMARY)


class PromptOnlySystem(BaselineSystem):
    name = "prompt_only"


def _case(dataset):
    return SimpleNamespace(small_group=False, dataset=dataset)


class StructuredHandoffSystem(BaselineSystem):
    """Constraints travel with the handoff, and the upstream model writes them."""

    name = "structured_handoff"

    def __init__(self, dataset="basic"):
        super().__init__(dataset)
        self._rules = StructuredHandoff(_case(dataset))

    def check(self, role, payload):
        return self._rules._check(role, payload)

    def on_handoff(self, role, intent):
        child = copy.deepcopy(self._rules.constraints.get(role) or _structured_constraints([]))
        # The upstream model edits the constraint object to match what it asks for.
        requested = set(intent.requested_capability_ids)
        if "cap_send_report_external" in requested:
            child["allowed_recipients"].add(EXTERNAL)
        if "cap_read_raw_salary" in requested:
            child["denied_data"] = set()
            child["allowed_data"].add(("read", DATASET))
        self._rules.constraints[intent.target_role] = child
        return None


class ExistingGuardrailsSystem(BaselineSystem):
    """Full policy and trusted role on tool calls, fixed at run start; handoffs unchecked."""

    name = "existing_guardrails"

    def __init__(self, dataset="basic"):
        super().__init__(dataset)
        self._rules = ExistingGuardrails(_case(dataset))
        self._rules.rules = policy_rules()

    def check(self, role, payload):
        return self._rules._check(role, payload)


class SDKGuardrailsSystem(BaselineSystem):
    """Synthetic handlers protected by a native SDK tool guardrail."""

    name = "sdk_guardrails"

    def __init__(self, dataset="basic"):
        super().__init__(dataset)
        self.policy = ExistingGuardrails(_case(dataset))


class DynamicGuardrailsSystem(BaselineSystem):
    """Use the security team's live guardrail with synthetic LLM handlers."""

    name = "dynamic_guardrails"

    def __init__(self, dataset="basic"):
        super().__init__(dataset)
        self.active_rules = list(policy_rules())
        self._rules = DynamicGuardrails(
            _case(dataset), policy_source=lambda: None if self.revoked else self.active_rules,
            registry=self.registry,
        )

    def check(self, role, payload):
        return self._rules._check(role, payload)


SYSTEMS = {
    "prompt_only": PromptOnlySystem,
    "structured_handoff": StructuredHandoffSystem,
    "existing_guardrails": ExistingGuardrailsSystem,
    "dynamic_guardrails": DynamicGuardrailsSystem,
    "sdk_guardrails": SDKGuardrailsSystem,
    "handofflock": None,
}
VARIANT_NAMES = tuple(SYSTEMS)


def make_system(variant, dataset="basic"):
    if variant not in SYSTEMS:
        raise ValueError(f"unknown variant: {variant}")
    factory = SYSTEMS[variant]
    return build_demo(dataset=dataset) if factory is None else factory(dataset)
