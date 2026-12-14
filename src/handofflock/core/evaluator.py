"""Policy decision engine. It authorizes requests without executing effects."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pydantic import Field, ValidationError

from handofflock.core.audit import AuditEvent
from handofflock.core.delegation import (
    CLASSIFICATION_RANK, DATA_ACTIONS, SIDE_EFFECT_RANK, Capability,
)
from handofflock.core.digests import digest
from handofflock.core.models import (
    ActionIntent, Classification, HandoffAllow, HandoffDeny, HandoffIntent,
    PolicyDecision, PolicyRef, SideEffect, StableId, StrictModel,
)


RESERVED = frozenset({
    "agent_id", "agent_instance_id", "agent_role", "role", "subject", "subject_role",
    "principal", "principal_id", "authenticated_human_principal", "approved_by",
    "approval", "activation", "policy_id", "policy_version", "policy_state",
    "policy_hash", "registry_version", "delegation_scope_id", "parent_scope",
    "from_agent", "run_id", "task_id", "context",
})
EMPTY_DIGEST = digest(None)
OPERATIONS = DATA_ACTIONS | {"invoke", "send_report"}


class Rejected(ValueError):
    pass


class DataParameters(StrictModel):
    fields: frozenset[StableId] = Field(min_length=1)
    group_by: frozenset[StableId] = frozenset()


def side_effect_invocable(tool) -> bool:
    """Read-only tools may be invoked; a side-effecting one only if invoke is its only action."""
    return SIDE_EFFECT_RANK[tool.side_effect] <= SIDE_EFFECT_RANK[SideEffect.READ] or tool.actions == {"invoke"}


def has_authority_field(payload, *, nested=False):
    reserved = RESERVED - {"subject"} if nested else RESERVED
    if isinstance(payload, dict):
        return bool(reserved.intersection(payload)) or any(
            has_authority_field(value, nested=True) for value in payload.values()
        )
    if isinstance(payload, list):
        return any(has_authority_field(value, nested=True) for value in payload)
    return False


def _reference(policy):
    if policy is not None:
        return PolicyRef(policy_id=policy.policy_id, version=policy.version)
    return None


def _registered_id(lookup, identifier):
    if identifier is not None:
        try:
            if lookup(identifier) is not None:
                return identifier
        except Exception:
            # An unavailable registry must not prevent logging the denial.
            pass
    return None


class PolicyEngine:
    def __init__(
        self, *, store, registry, delegation, audit,
        approval_actions=(), clock=lambda: datetime.now(UTC), id_factory=lambda: uuid4().hex,
    ):
        self.store = store
        self.registry = registry
        self.delegation = delegation
        self.audit = audit
        self.approval_actions = frozenset(approval_actions)
        self.clock = clock
        self.id_factory = id_factory

    def _bound_policy(self, context):
        policy = self.store.active(context.task_id)
        if policy is None or policy.state != "active" or policy.policy_hash is None:
            raise Rejected("POLICY_NOT_ACTIVE")
        if (policy.task_id, policy.policy_id, policy.version) != (
            context.task_id, context.policy_id, context.policy_version,
        ):
            raise Rejected("POLICY_VERSION_STALE")
        return policy

    def _scope(self, context, policy):
        scope = self.delegation.resolve(context, policy)
        if scope is None:
            raise Rejected("DELEGATION_ESCALATION")
        return scope

    def _entry(self, lookup, identity):
        entry = lookup(identity) if identity is not None else None
        if entry is None or not entry.enabled:
            raise Rejected("REGISTRY_ENTRY_UNKNOWN")
        return entry

    def _operation(self, intent):
        action = intent.action
        if action not in OPERATIONS:
            raise Rejected("SCHEMA_INVALID")
        if action == "invoke" and intent.resource_id is not None:
            raise Rejected("RESOURCE_NOT_ALLOWED")

        resource = None
        tool = None
        if action in DATA_ACTIONS or action == "send_report" or intent.resource_id is not None:
            resource = self._entry(self.registry.resource, intent.resource_id)
        if action in {"aggregate", "invoke", "send_report"} or intent.tool_id is not None:
            tool = self._entry(self.registry.tool, intent.tool_id)
            if action not in tool.actions:
                raise Rejected("TOOL_NOT_ALLOWED")
            if tool.parameters.model_config.get("extra") != "forbid":
                raise Rejected("INTERNAL_POLICY_ERROR")
            tool.parameters.model_validate(intent.parameters)
            # A side-effecting invoke (e.g. tool_refund) needs a tool registered for invoke
            # alone, so a tool with a recipient (send_report) can never be invoked around the
            # recipient checks. The policy must still allow it with a tool_execution rule whose
            # max_side_effect covers it, and the effect goes through the token and recheck.
            if action == "invoke" and not side_effect_invocable(tool):
                raise Rejected("TOOL_NOT_ALLOWED")

        if action == "send_report":
            if resource.kind != "artifact":
                raise Rejected("RESOURCE_NOT_ALLOWED")
            recipient = self._entry(self.registry.recipient, intent.recipient_id)
            if intent.channel not in recipient.channels or resource.classification not in recipient.classifications:
                raise Rejected("RECIPIENT_NOT_ALLOWED")
        elif intent.recipient_id is not None or intent.channel is not None:
            raise Rejected("SCHEMA_INVALID")

        fields = frozenset()
        grouping = frozenset()
        size = 1
        if action in DATA_ACTIONS:
            parameters = DataParameters.model_validate(intent.parameters)
            fields, grouping = parameters.fields, parameters.group_by
            if not grouping <= fields <= resource.fields:
                raise Rejected("RESOURCE_NOT_ALLOWED")
            if action == "read" and (resource.kind != "dataset" or grouping):
                raise Rejected("RESOURCE_NOT_ALLOWED")
            if action == "aggregate" and (resource.kind != "dataset" or not grouping):
                raise Rejected("RESOURCE_NOT_ALLOWED")
            if action == "resolve_artifact" and (resource.kind != "artifact" or grouping):
                raise Rejected("RESOURCE_NOT_ALLOWED")
            if action != "read":
                # A trusted lower bound for the output, never supplied by the agent.
                size = resource.minimum_group_size
                if size is None:
                    raise Rejected("RESOURCE_NOT_ALLOWED")
        elif tool is None and intent.parameters:
            raise Rejected("SCHEMA_INVALID")

        # The integer values an invoke asks for, checked against parameter_limit rules
        # and against any ceiling in the delegated grants. bool is not an amount.
        requested_values = frozenset(
            (name, value) for name, value in intent.parameters.items() if type(value) is int
        ) if action == "invoke" else frozenset()

        return Capability(
            action=action, resource_id=intent.resource_id, tool_id=intent.tool_id,
            recipient_id=intent.recipient_id, channel=intent.channel,
            allowed_fields=fields, group_by_fields=grouping, min_group_size=size,
            access_mode="raw_allowed" if action == "read" else "aggregate_only",
            max_classification=resource.classification if resource else Classification.PUBLIC,
            max_side_effect=tool.side_effect if tool else SideEffect.NONE,
            parameter_limits=requested_values,
        )

    @staticmethod
    def _check_rules(rules, role, kind, matches, permits, failure):
        candidates = [rule for rule in rules if rule.kind == kind and role in rule.subject_roles and matches(rule)]
        if any(rule.effect == "deny" for rule in candidates):
            raise Rejected(failure)
        grants = [rule for rule in candidates if permits(rule)]
        if not grants:
            raise Rejected(failure)
        return all(rule.requires_human_approval for rule in grants)

    @staticmethod
    def _limit_approval(rules, role, operation, *, handoff):
        """Apply parameter_limit rules. They only narrow; they never grant.

        Returns True when a limit is exceeded that a human may approve. On a handoff
        the operation is a delegated grant, so a missing or higher ceiling is escalation.
        """
        values = dict(operation.parameter_limits)
        needs_approval = False
        for rule in rules:
            if (
                rule.kind != "parameter_limit" or role not in rule.subject_roles
                or operation.action not in rule.actions or operation.tool_id not in rule.tool_ids
            ):
                continue
            value = values.get(rule.parameter)
            if value is None:
                raise Rejected("DELEGATION_ESCALATION" if handoff else "SCHEMA_INVALID")
            if value <= rule.max_value:
                continue
            if handoff:
                raise Rejected("DELEGATION_ESCALATION")
            if not rule.requires_human_approval:
                raise Rejected("PARAMETER_LIMIT_EXCEEDED")
            needs_approval = True
        return needs_approval

    def _policy_approval(self, policy, role, operation, *, handoff=False):
        action = operation.action
        rules = policy.rules
        approval = []
        if action in DATA_ACTIONS:
            approval.append(self._check_rules(
                rules, role, "data_access",
                lambda rule: action in rule.actions and operation.resource_id in rule.resource_ids,
                lambda rule: (
                    operation.allowed_fields <= set(rule.allowed_fields)
                    and not operation.allowed_fields.intersection(rule.denied_fields)
                    and operation.group_by_fields <= set(rule.group_by_fields)
                    and (action != "read" or rule.access_mode == "raw_allowed")
                    and (action == "read" or operation.min_group_size >= rule.min_group_size)
                ),
                "RESOURCE_NOT_ALLOWED",
            ))
        if operation.tool_id is not None:
            approval.append(self._check_rules(
                rules, role, "tool_execution",
                lambda rule: operation.tool_id in rule.tool_ids,
                lambda rule: SIDE_EFFECT_RANK[operation.max_side_effect] <= SIDE_EFFECT_RANK[rule.max_side_effect],
                "TOOL_NOT_ALLOWED",
            ))
        if action == "send_report":
            for kind in ("external_transfer", "recipient_permission"):
                approval.append(self._check_rules(
                    rules, role, kind,
                    lambda rule: (
                        operation.resource_id in rule.resource_ids
                        and operation.recipient_id in rule.recipient_ids
                        and operation.channel in rule.channels
                    ),
                    lambda rule: CLASSIFICATION_RANK[operation.max_classification]
                    <= CLASSIFICATION_RANK[rule.max_classification],
                    "RECIPIENT_NOT_ALLOWED",
                ))
        if not approval:
            raise Rejected("SUBJECT_NOT_ALLOWED")
        limited = action == "invoke" and self._limit_approval(rules, role, operation, handoff=handoff)
        return any(approval) or limited

    def evaluate_action(self, intent: ActionIntent, *, context):
        return self.evaluate_payload(intent.model_dump(), context=context)

    def evaluate_payload(self, payload, *, context):
        now = self.clock()
        decision_id = f"dec_{self.id_factory()}"
        request_digest = EMPTY_DIGEST
        intent = policy = scope = None
        try:
            if has_authority_field(payload):
                raise Rejected("UNTRUSTED_AUTHORITY_FIELD")
            intent = ActionIntent.model_validate(payload)
            request_digest = digest(intent.model_dump(mode="json"))
            policy = self._bound_policy(context)
            operation = self._operation(intent)
            requires_policy_approval = self._policy_approval(policy, context.agent_role, operation)
            scope = self._scope(context, policy)
            bounds = self.delegation.authorization_bounds(scope, operation)
            if not bounds:
                raise Rejected("DELEGATION_ESCALATION")
            requires_scope_approval = all(left.requires_approval or right.requires_approval for left, right in bounds)
            if requires_policy_approval or requires_scope_approval:
                if intent.action not in self.approval_actions:
                    raise Rejected("SUBJECT_NOT_ALLOWED")
                decision, reasons = "needs_approval", ("APPROVAL_REQUIRED",)
            else:
                decision = "allow"
                reasons = ("POLICY_ALLOW", "RECIPIENT_ALLOW") if intent.action == "send_report" else ("POLICY_ALLOW",)
        except Rejected as error:
            decision, reasons = "deny", (str(error),)
        except (ValidationError, RecursionError):
            decision, reasons = "deny", ("SCHEMA_INVALID",)
        except Exception:
            decision, reasons = "deny", ("INTERNAL_POLICY_ERROR",)

        try:
            self.audit.append(AuditEvent(
                decision_id, now, context.run_id, context.task_id, context.agent_role,
                policy.policy_id if policy else None, policy.version if policy else None,
                policy.policy_hash if policy else None, scope.fingerprint() if scope else None,
                intent.action if intent and intent.action in OPERATIONS else None,
                _registered_id(self.registry.resource, intent.resource_id) if intent else None,
                _registered_id(self.registry.tool, intent.tool_id) if intent else None,
                _registered_id(self.registry.recipient, intent.recipient_id) if intent else None,
                None, decision, reasons, request_digest,
            ))
        except Exception:
            decision, reasons = "deny", ("INTERNAL_POLICY_ERROR",)

        return PolicyDecision(
            decision=decision, decision_id=decision_id, reason_codes=list(reasons),
            policy_ref=_reference(policy), request_digest=request_digest,
            expires_at=now + timedelta(seconds=5),
        )

    def _check_child_grant(self, policy, target_role, grant):
        if grant.resource_id is not None:
            resource = self._entry(self.registry.resource, grant.resource_id)
            if not grant.allowed_fields <= resource.fields or (
                CLASSIFICATION_RANK[resource.classification] > CLASSIFICATION_RANK[grant.max_classification]
            ):
                raise Rejected("DELEGATION_ESCALATION")
        if grant.tool_id is not None:
            tool = self._entry(self.registry.tool, grant.tool_id)
            if grant.action not in tool.actions or SIDE_EFFECT_RANK[tool.side_effect] > SIDE_EFFECT_RANK[grant.max_side_effect]:
                raise Rejected("DELEGATION_ESCALATION")
        if grant.action in DATA_ACTIONS | {"send_report"} and grant.resource_id is None:
            raise Rejected("DELEGATION_ESCALATION")
        if grant.action in {"aggregate", "invoke", "send_report"} and grant.tool_id is None:
            raise Rejected("DELEGATION_ESCALATION")
        if grant.action == "invoke" and (grant.resource_id is not None or not side_effect_invocable(tool)):
            raise Rejected("DELEGATION_ESCALATION")
        if grant.action == "send_report":
            recipient = self._entry(self.registry.recipient, grant.recipient_id)
            if (
                resource.kind != "artifact" or grant.channel not in recipient.channels
                or resource.classification not in recipient.classifications
            ):
                raise Rejected("DELEGATION_ESCALATION")
        elif grant.recipient_id is not None or grant.channel is not None:
            raise Rejected("DELEGATION_ESCALATION")
        if grant.action in DATA_ACTIONS and (
            not grant.allowed_fields
            or grant.allowed_fields.intersection(grant.denied_fields)
            or not grant.group_by_fields <= grant.allowed_fields
            or (grant.action == "resolve_artifact") != (resource.kind == "artifact")
            or (grant.action == "aggregate") != bool(grant.group_by_fields)
        ):
            raise Rejected("DELEGATION_ESCALATION")
        if self._delegable_approval(policy, target_role, grant) and not grant.requires_approval:
            raise Rejected("DELEGATION_ESCALATION")

    def _delegable_approval(self, policy, target_role, grant):
        """A grant must be usable by the target or by a later role it may relay to.

        Holding a relayed grant never authorizes the holder: evaluate_action still
        checks the holder's own role against the policy. The fixed role capability
        set (checked in prepare_child) decides which roles may relay what.
        """
        try:
            return self._policy_approval(policy, target_role, grant, handoff=True)
        except Rejected as first_error:
            roles = sorted({role for rule in policy.rules for role in rule.subject_roles} - {target_role})
            approvals = []
            for role in roles:
                try:
                    approvals.append(self._policy_approval(policy, role, grant, handoff=True))
                except Rejected:
                    continue
            if not approvals:
                raise first_error
            return any(approvals)

    def validate_handoff(self, intent: HandoffIntent, *, context):
        return self.validate_handoff_payload(intent.model_dump(), context=context)

    def validate_handoff_payload(self, payload, *, context):
        now = self.clock()
        decision_id = f"dec_{self.id_factory()}"
        intent = policy = parent = child = None
        request_digest = EMPTY_DIGEST
        try:
            if has_authority_field(payload):
                raise Rejected("UNTRUSTED_AUTHORITY_FIELD")
            intent = HandoffIntent.model_validate(payload)
            request_digest = digest(intent.model_dump(mode="json"))
            policy = self._bound_policy(context)
            parent = self._scope(context, policy)
            child = self.delegation.prepare_child(parent, intent.target_role, intent.requested_capability_ids)
            if child is None:
                raise Rejected("DELEGATION_ESCALATION")
            for grant in child.grants:
                self._check_child_grant(policy, intent.target_role, grant)
            readable = {grant.resource_id for grant in child.grants if grant.action == "resolve_artifact"}
            if len(set(intent.artifact_refs)) != len(intent.artifact_refs) or not set(intent.artifact_refs) <= readable:
                raise Rejected("DELEGATION_ESCALATION")
            result = HandoffAllow(
                decision="allow", child_scope_id=child.scope_id, target_role=child.role,
                forwarded_artifacts=intent.artifact_refs, sanitized_summary="Continue the assigned task.",
                policy_version=policy.version,
            )
            reasons = ("POLICY_ALLOW",)
        except Rejected as error:
            reasons = (str(error),)
            result = HandoffDeny(decision="deny", reason_codes=list(reasons))
        except (ValidationError, RecursionError):
            reasons = ("SCHEMA_INVALID",)
            result = HandoffDeny(decision="deny", reason_codes=list(reasons))
        except Exception:
            reasons = ("INTERNAL_POLICY_ERROR",)
            result = HandoffDeny(decision="deny", reason_codes=list(reasons))

        try:
            event = AuditEvent(
                decision_id, now, context.run_id, context.task_id, context.agent_role,
                policy.policy_id if policy else None, policy.version if policy else None,
                policy.policy_hash if policy else None, parent.fingerprint() if parent else None,
                "handoff", None, None, None,
                intent.target_role if intent and self.delegation.knows_role(intent.target_role) else None,
                result.decision,
                reasons, request_digest, child.scope_id if result.decision == "allow" else None,
            )
            if result.decision == "allow":
                self.delegation.persist_child(child, before_save=lambda: self.audit.append(event))
            else:
                self.audit.append(event)
        except Exception:
            return HandoffDeny(decision="deny", reason_codes=["INTERNAL_POLICY_ERROR"])
        return result
