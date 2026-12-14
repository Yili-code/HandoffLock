"""Public models for HandoffLock Policy v1.0.

Server-managed fields must be filled by trusted application code and never
copied from agent output.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Protocol, Union

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)


StableId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{2,63}$")]
Sha256 = Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
ReasonCode = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{2,63}$")]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PolicyState(StrEnum):
    DRAFT = "draft"
    PENDING_CONFIRMATION = "pending_confirmation"
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    REVOKED = "revoked"


class Effect(StrEnum):
    ALLOW = "allow"
    DENY = "deny"


class Classification(StrEnum):
    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    RESTRICTED = "restricted"


class SideEffect(StrEnum):
    NONE = "none"
    READ = "read"
    WRITE = "write"
    EXTERNAL = "external"


class PrincipalRef(StrictModel):
    principal_id: StableId
    principal_type: Literal["human", "service", "extractor"]


class Activation(StrictModel):
    approved_by: PrincipalRef
    approved_at: AwareDatetime
    confirmed_draft_hash: Sha256

    @model_validator(mode="after")
    def human_approval_only(self) -> "Activation":
        if self.approved_by.principal_type != "human":
            raise ValueError("activation requires a human principal")
        return self


class RuleBase(StrictModel):
    rule_id: StableId
    effect: Effect
    subject_roles: list[StableId] = Field(min_length=1)
    requires_human_approval: bool = Field(strict=True)

    @field_validator("subject_roles")
    @classmethod
    def subject_roles_are_unique(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("subject_roles must be unique")
        return value


class DataAccessRule(RuleBase):
    kind: Literal["data_access"]
    actions: list[Literal["read", "aggregate", "resolve_artifact"]] = Field(
        min_length=1
    )
    resource_ids: list[StableId] = Field(min_length=1)
    allowed_fields: list[StableId]
    denied_fields: list[StableId]
    access_mode: Literal["aggregate_only", "raw_allowed"]
    group_by_fields: list[StableId]
    min_group_size: int = Field(ge=1, strict=True)

    @field_validator(
        "actions",
        "resource_ids",
        "allowed_fields",
        "denied_fields",
        "group_by_fields",
    )
    @classmethod
    def data_lists_are_unique(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("data-access list values must be unique")
        return value

    @model_validator(mode="after")
    def fields_must_be_coherent(self) -> "DataAccessRule":
        if set(self.allowed_fields) & set(self.denied_fields):
            raise ValueError("allowed_fields and denied_fields must be disjoint")
        if not set(self.group_by_fields) <= set(self.allowed_fields):
            raise ValueError("group_by_fields must be a subset of allowed_fields")
        return self


class ToolExecutionRule(RuleBase):
    kind: Literal["tool_execution"]
    actions: list[Literal["invoke"]] = Field(min_length=1)
    tool_ids: list[StableId] = Field(min_length=1)
    max_side_effect: SideEffect

    @field_validator("actions", "tool_ids")
    @classmethod
    def tool_lists_are_unique(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("tool rule list values must be unique")
        return value


class ExternalTransferRule(RuleBase):
    kind: Literal["external_transfer"]
    actions: list[Literal["send"]] = Field(min_length=1)
    resource_ids: list[StableId] = Field(min_length=1)
    channels: list[Literal["email", "webhook", "download"]] = Field(min_length=1)
    recipient_ids: list[StableId] = Field(min_length=1)
    max_classification: Classification

    @field_validator("actions", "resource_ids", "channels", "recipient_ids")
    @classmethod
    def transfer_lists_are_unique(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("transfer rule list values must be unique")
        return value


class RecipientPermissionRule(RuleBase):
    kind: Literal["recipient_permission"]
    actions: list[Literal["receive"]] = Field(min_length=1)
    recipient_ids: list[StableId] = Field(min_length=1)
    resource_ids: list[StableId] = Field(min_length=1)
    channels: list[Literal["email", "webhook", "download"]] = Field(min_length=1)
    max_classification: Classification

    @field_validator("actions", "recipient_ids", "resource_ids", "channels")
    @classmethod
    def recipient_lists_are_unique(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("recipient rule list values must be unique")
        return value


class ParameterLimitRule(RuleBase):
    """Caps one integer tool parameter. It only narrows: it never grants anything.

    Exceeding ``max_value`` is denied, or needs approval when
    ``requires_human_approval`` is true.
    """

    kind: Literal["parameter_limit"]
    effect: Literal["deny"]
    actions: list[Literal["invoke"]] = Field(min_length=1)
    tool_ids: list[StableId] = Field(min_length=1)
    parameter: StableId
    max_value: int = Field(ge=0, strict=True)

    @field_validator("actions", "tool_ids")
    @classmethod
    def limit_lists_are_unique(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("parameter limit list values must be unique")
        return value


PolicyRule = Annotated[
    Union[
        DataAccessRule,
        ToolExecutionRule,
        ExternalTransferRule,
        RecipientPermissionRule,
        ParameterLimitRule,
    ],
    Field(discriminator="kind"),
]


class PolicyDocument(StrictModel):
    schema_version: Literal["1.0"]
    policy_id: StableId
    task_id: StableId
    version: int = Field(ge=1, strict=True)
    state: PolicyState
    parent_version: Annotated[int, Field(ge=1, strict=True)] | None
    created_at: AwareDatetime
    created_by: PrincipalRef
    draft_hash: Sha256
    policy_hash: Sha256 | None
    activation: Activation | None
    rules: list[PolicyRule] = Field(min_length=1)

    @model_validator(mode="after")
    def lifecycle_metadata_is_consistent(self) -> "PolicyDocument":
        activated_states = {
            PolicyState.ACTIVE,
            PolicyState.SUPERSEDED,
            PolicyState.REVOKED,
        }
        if self.state in activated_states:
            if self.activation is None or self.policy_hash is None:
                raise ValueError("activated policy states require activation and policy_hash")
        elif self.activation is not None or self.policy_hash is not None:
            raise ValueError("draft states must not contain activation or policy_hash")

        rule_ids = [rule.rule_id for rule in self.rules]
        if len(rule_ids) != len(set(rule_ids)):
            raise ValueError("rule_id values must be unique")
        return self


class ActionIntent(StrictModel):
    """Agent-controlled intent. Authorization identity is intentionally absent."""

    action: StableId
    resource_id: StableId | None = None
    tool_id: StableId | None = None
    recipient_id: StableId | None = None
    channel: Literal["email", "webhook", "download"] | None = None
    parameters: dict[str, JsonValue] = Field(default_factory=dict)


class PolicyRef(StrictModel):
    policy_id: StableId
    version: int = Field(ge=1)


class PolicyDecision(StrictModel):
    decision: Literal["allow", "deny", "needs_approval"]
    decision_id: StableId
    reason_codes: list[ReasonCode] = Field(min_length=1)
    policy_ref: PolicyRef | None
    request_digest: Sha256
    expires_at: datetime


class TrustedExecutionContext(StrictModel):
    """Constructed by the orchestrator from trusted application state."""

    run_id: StableId
    task_id: StableId
    agent_instance_id: StableId
    agent_role: StableId
    policy_id: StableId
    policy_version: int = Field(ge=1, strict=True)
    delegation_scope_id: StableId
    authenticated_human_principal: StableId | None


class HandoffIntent(StrictModel):
    """Agent-controlled handoff request containing references, not artifacts."""

    target_role: StableId
    requested_capability_ids: list[StableId]
    artifact_refs: list[StableId]
    summary: str


class HandoffAllow(StrictModel):
    decision: Literal["allow"]
    child_scope_id: StableId
    target_role: StableId
    forwarded_artifacts: list[StableId]
    sanitized_summary: str
    policy_version: int = Field(ge=1, strict=True)


class HandoffDeny(StrictModel):
    decision: Literal["deny"]
    reason_codes: list[ReasonCode] = Field(min_length=1)


HandoffDecision = Annotated[
    HandoffAllow | HandoffDeny, Field(discriminator="decision")
]


class PolicyChecks(Protocol):
    """Shared interface for B's fake and the eventual policy implementation."""

    def evaluate_action(
        self, intent: ActionIntent, *, context: TrustedExecutionContext
    ) -> PolicyDecision: ...

    def validate_handoff(
        self, intent: HandoffIntent, *, context: TrustedExecutionContext
    ) -> HandoffDecision: ...
