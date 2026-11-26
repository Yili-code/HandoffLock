import json
from contextlib import contextmanager
from datetime import UTC, datetime
from itertools import count
from pathlib import Path

import pytest
from pydantic import Field

from handofflock.core.audit import AuditLog
from handofflock.core.delegation import Capability, Delegation, Scope
from handofflock.core.evaluator import DataParameters, PolicyEngine
from handofflock.core.models import (
    ActionIntent, HandoffIntent, PrincipalRef, StrictModel, TrustedExecutionContext,
)
from handofflock.core.policy_store import PolicyStore
from handofflock.core.registries import Recipient, Registry, Resource, Tool


ROOT = Path(__file__).resolve().parents[1]
CLOCK = datetime(2026, 11, 26, 8, tzinfo=UTC)
OWNER = PrincipalRef(principal_type="human", principal_id="human_owner")
EXTRACTOR = PrincipalRef(principal_type="extractor", principal_id="extractor_service")
TASK = "task_salary_demo"
POLICY = "pol_salary_demo"
DATASET = "salary_dataset"
AGGREGATE = "artifact_department_aggregate"
REPORT = "artifact_department_salary_report"
AGGREGATE_TOOL = "tool_salary_aggregate"
EMAIL_TOOL = "tool_simulated_email"
FINANCE = "recipient_finance_manager"
EXTERNAL = "recipient_external_analyst"
AGGREGATE_INTENT = ActionIntent(
    action="aggregate", resource_id=DATASET, tool_id=AGGREGATE_TOOL,
    parameters={"fields": ["department", "salary"], "group_by": ["department"]},
)
SEND_INTENT = ActionIntent(
    action="send_report", resource_id=REPORT, tool_id=EMAIL_TOOL,
    recipient_id=FINANCE, channel="email", parameters={"subject": "Department salary summary"},
)
RAW_INTENT = ActionIntent(action="read", resource_id=DATASET, parameters={"fields": ["salary"]})
HANDOFF_INTENT = HandoffIntent(
    target_role="report_agent", requested_capability_ids=["cap_resolve_department_aggregate"],
    artifact_refs=[AGGREGATE], summary="Write a report.",
)
AGGREGATE_GRANT = Capability(
    action="aggregate", tool_id=AGGREGATE_TOOL, resource_id=DATASET,
    allowed_fields={"department", "salary"}, group_by_fields={"department"}, min_group_size=5,
    max_classification="restricted", max_side_effect="read", denied_fields={"employee_id"},
)
RESOLVE_GRANT = Capability(
    action="resolve_artifact", resource_id=AGGREGATE, max_classification="internal",
    allowed_fields={"department", "average_salary"}, min_group_size=5,
)
SEND_GRANT = Capability(
    action="send_report", resource_id=REPORT, tool_id=EMAIL_TOOL,
    recipient_id=FINANCE, channel="email", max_classification="internal", max_side_effect="external",
)
RAW_GRANT = Capability(
    action="read", resource_id=DATASET, allowed_fields={"salary"},
    access_mode="raw_allowed", max_classification="restricted",
)
ROLE_GRANTS = {
    "analysis_agent": (AGGREGATE_GRANT,),
    "report_agent": (RESOLVE_GRANT, RAW_GRANT),
    "delivery_agent": (SEND_GRANT,),
}


class EmailParameters(StrictModel):
    subject: str = Field(min_length=1, max_length=120)


def examples():
    return json.loads((ROOT / "examples" / "check-io.json").read_text(encoding="utf-8"))


def sample_rules():
    return json.loads((ROOT / "examples" / "active-policy.json").read_text(encoding="utf-8"))["rules"]


def draft(store, rules=None, *, policy_id=POLICY, task_id=TASK):
    return store.create_draft(
        policy_id=policy_id, task_id=task_id, creator=EXTRACTOR,
        rules=sample_rules() if rules is None else rules,
    )


def confirm(store, doc, revision, *, expected_active=None, **options):
    return store.activate(doc.policy_id, doc.version, **({
        "expected_revision": revision,
        "confirmed_hash": doc.draft_hash,
        "approver": OWNER,
        "authorized_task_id": doc.task_id,
        "expected_active": expected_active,
    } | options))


def activate(store, rules=None, *, expected_active=None):
    doc, rev = draft(store, rules)
    doc, rev = store.submit(doc.policy_id, doc.version, expected_revision=rev)
    return confirm(store, doc, rev, expected_active=expected_active)


@pytest.fixture
def store():
    store = PolicyStore(clock=lambda: CLOCK)
    yield store
    store.close()


def make_registry(*, group_size=5, email_enabled=True, email_side_effect="external"):
    return Registry(
        resources=[
            Resource(
                resource_id=DATASET, classification="restricted", kind="dataset",
                fields={"department", "salary", "employee_id"}, minimum_group_size=group_size,
            ),
            Resource(
                resource_id=AGGREGATE, classification="internal", kind="artifact",
                fields={"department", "average_salary"}, minimum_group_size=5,
            ),
            Resource(
                resource_id=REPORT, classification="internal", kind="artifact",
                fields={"department", "average_salary"}, minimum_group_size=5,
            ),
        ],
        recipients=[
            Recipient(recipient_id=FINANCE, channels={"email"}, classifications={"internal"}),
            Recipient(recipient_id=EXTERNAL, channels={"email"}, classifications={"internal"}),
        ],
        tools=[
            Tool(tool_id=AGGREGATE_TOOL, actions={"aggregate"}, side_effect="read", parameters=DataParameters),
            Tool(
                tool_id=EMAIL_TOOL, actions={"send_report", "invoke"}, side_effect=email_side_effect,
                enabled=email_enabled, parameters=EmailParameters,
            ),
        ],
    )


def context(role, policy, *, scope_id=None):
    return TrustedExecutionContext(
        run_id="run_salary_demo", task_id=TASK, agent_role=role,
        agent_instance_id=f"instance_{role}", policy_id=policy.policy_id,
        policy_version=policy.version, delegation_scope_id=scope_id or f"scope_{role}",
        authenticated_human_principal=None,
    )


@pytest.fixture
def make_engine(store):
    def build(
        *, rules=None, registry=None, root_denies=(), approval_actions=(),
        capabilities=None, role_grants=None,
    ):
        policy, _ = activate(store, rules)
        registry = registry or make_registry()
        audit = AuditLog()
        ids = count(1)
        delegation = Delegation(
            capabilities=capabilities or {
                "cap_resolve_department_aggregate": RESOLVE_GRANT,
                "cap_read_raw_salary": RAW_GRANT,
                "cap_send_report": SEND_GRANT,
            },
            role_grants=role_grants or ROLE_GRANTS, id_factory=lambda: f"child_{next(ids)}",
        )
        for role, grants in {
            "analysis_agent": (AGGREGATE_GRANT, RESOLVE_GRANT),
            "report_agent": (RESOLVE_GRANT, RAW_GRANT),
            "delivery_agent": (SEND_GRANT,),
        }.items():
            execution = context(role, policy)
            delegation.register_root(Scope(
                scope_id=execution.delegation_scope_id, run_id=execution.run_id,
                task_id=TASK, role=role, policy_id=POLICY, policy_version=policy.version,
                policy_hash=policy.policy_hash, grants=grants,
                denies=frozenset(root_denies) if role == "analysis_agent" else frozenset(),
            ))
        engine = PolicyEngine(
            store=store, registry=registry, delegation=delegation, audit=audit,
            approval_actions=approval_actions, clock=lambda: CLOCK, id_factory=lambda: next(ids),
        )
        return engine, policy
    return build
