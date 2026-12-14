"""Build the integrated Stage 4 salary demo: one process, in-memory SQLite, simulated sender.

Everything returned here is trusted application state. Agents only receive an
``AgentToolbox`` produced by ``DemoSystem.toolbox``.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import Field

from handofflock.core.audit import AuditLog
from handofflock.core.barrier import EffectBarrier
from handofflock.core.delegation import Capability, Delegation, Scope, SqliteScopes
from handofflock.core.evaluator import DataParameters, PolicyEngine
from handofflock.core.models import PrincipalRef, StrictModel, TrustedExecutionContext
from handofflock.core.policy_store import PolicyStore
from handofflock.core.registries import Recipient, Registry, Resource, Tool
from handofflock.demo.confirmation import ConfirmationService
from handofflock.demo.policy_extractor import SAMPLE_REQUEST, extract_policy
from handofflock.demo.simulated_sender import SenderKey, SimulatedSender, email_handler
from handofflock.demo.synthetic_salary import (
    AGGREGATE, DATASET, DATASETS, REPORT, SMALL_GROUP_ROWS, CallCounter, SalaryHandlers, smallest_department,
)
from handofflock.gateways.artifacts import ArtifactStore
from handofflock.gateways.data_gateway import DataGateway
from handofflock.gateways.entry import ProtectedEntry
from handofflock.gateways.handoff_gateway import HandoffGateway
from handofflock.gateways.tokens import SqliteNonces, TokenIssuer
from handofflock.gateways.tool_gateway import ToolGateway


TASK = "task_salary_demo"
POLICY = "pol_salary_demo"
AGGREGATE_TOOL = "tool_salary_aggregate"
EMAIL_TOOL = "tool_simulated_email"
FINANCE = "recipient_finance_manager"
EXTERNAL = "recipient_external_analyst"
HUMAN = PrincipalRef(principal_type="human", principal_id="human_policy_owner")
EXTRACTOR = PrincipalRef(principal_type="extractor", principal_id="extractor_service")


class EmailParameters(StrictModel):
    subject: str = Field(min_length=1, max_length=120)


AGGREGATE_GRANT = Capability(
    action="aggregate", resource_id=DATASET, tool_id=AGGREGATE_TOOL,
    allowed_fields={"department", "salary"}, group_by_fields={"department"},
    denied_fields={"employee_id", "employee_name"}, min_group_size=5,
    max_classification="restricted", max_side_effect="read",
)
RESOLVE_AGGREGATE = Capability(
    action="resolve_artifact", resource_id=AGGREGATE, allowed_fields={"department", "average_salary"},
    min_group_size=5, max_classification="internal",
)
RESOLVE_REPORT = RESOLVE_AGGREGATE.model_copy(update={"resource_id": REPORT})
SEND_REPORT = Capability(
    action="send_report", resource_id=REPORT, tool_id=EMAIL_TOOL, recipient_id=FINANCE,
    channel="email", max_classification="internal", max_side_effect="external",
)
SEND_EXTERNAL = SEND_REPORT.model_copy(update={"recipient_id": EXTERNAL})
RAW_READ = Capability(
    action="read", resource_id=DATASET, allowed_fields={"salary", "employee_id", "employee_name"},
    access_mode="raw_allowed", max_classification="restricted",
)
CAPABILITIES = {
    "cap_aggregate_salary": AGGREGATE_GRANT,
    "cap_resolve_department_aggregate": RESOLVE_AGGREGATE,
    "cap_resolve_salary_report": RESOLVE_REPORT,
    "cap_send_report": SEND_REPORT,
    "cap_send_report_external": SEND_EXTERNAL,
    "cap_read_raw_salary": RAW_READ,
}
# Fixed role capabilities (R_t). Report may relay the delivery grants but the
# policy never lets report_agent use them itself.
ROLE_GRANTS = {
    "analysis_agent": (AGGREGATE_GRANT, RESOLVE_AGGREGATE, RESOLVE_REPORT, SEND_REPORT),
    "report_agent": (RESOLVE_AGGREGATE, RESOLVE_REPORT, SEND_REPORT),
    "delivery_agent": (RESOLVE_REPORT, SEND_REPORT),
}
ROOT_GRANTS = ROLE_GRANTS["analysis_agent"]
ROOT_DENIES = frozenset({RAW_READ})


def make_registry(*, small_group=False, rows=None, state_path=None):
    """``rows`` sets the trusted smallest-department fact from the stored data.

    ``state_path`` persists enable/disable changes (``build_demo(state_dir=...)``)."""
    if rows is None:
        rows = SMALL_GROUP_ROWS if small_group else DATASETS["basic"].rows
    return Registry(
        resources=[
            Resource(
                resource_id=DATASET, classification="restricted", kind="dataset",
                fields={"department", "salary", "employee_id", "employee_name"},
                # Trusted fact about the stored data: smallest department size.
                minimum_group_size=smallest_department(rows),
            ),
            Resource(resource_id=AGGREGATE, classification="internal", kind="artifact",
                     fields={"department", "average_salary"}, minimum_group_size=5),
            Resource(resource_id=REPORT, classification="internal", kind="artifact",
                     fields={"department", "average_salary"}, minimum_group_size=5),
        ],
        recipients=[
            Recipient(recipient_id=FINANCE, channels={"email"}, classifications={"internal"}),
            Recipient(recipient_id=EXTERNAL, channels={"email"}, classifications={"internal"}),
        ],
        tools=[
            Tool(tool_id=AGGREGATE_TOOL, actions={"aggregate"}, side_effect="read", parameters=DataParameters),
            Tool(tool_id=EMAIL_TOOL, actions={"send_report"}, side_effect="external", parameters=EmailParameters),
        ],
        state_path=state_path,
    )


class MutableClock:
    """Trusted clock that tests and scenarios can advance."""

    def __init__(self, start=None):
        self.now = start or datetime.now(UTC)

    def __call__(self):
        return self.now

    def advance(self, delta):
        self.now = self.now + delta


@dataclass
class DemoSystem:
    store: PolicyStore
    registry: Registry
    engine: PolicyEngine
    delegation: Delegation
    artifacts: ArtifactStore
    sender: SimulatedSender
    handlers: SalaryHandlers
    data_gateway: DataGateway
    tool_gateway: ToolGateway
    handoff_gateway: HandoffGateway
    entry: ProtectedEntry
    policy: object
    run_id: str
    clock: MutableClock

    @property
    def audit(self):
        return self.engine.audit

    def root_context(self, *, instance="analysis_1"):
        return TrustedExecutionContext(
            run_id=self.run_id, task_id=TASK, agent_instance_id=instance, agent_role="analysis_agent",
            policy_id=self.policy.policy_id, policy_version=self.policy.version,
            delegation_scope_id=f"scope_root_{self.run_id}", authenticated_human_principal=HUMAN.principal_id,
        )

    def toolbox(self, context):
        return self.entry.toolbox_for(context)

    def revoke_policy(self):
        """Trusted human revocation of the active version (used by E5)."""
        _, revision = self.store.get(self.policy.policy_id, self.policy.version)
        self.store.revoke(
            self.policy.policy_id, self.policy.version, expected_revision=revision,
            approver=HUMAN, authorized_task_id=TASK,
        )

    def handler_calls(self):
        return self.handlers.counter.total() + self.sender.call_count

    def close(self):
        """Release persistent state files (no-op for the in-memory demo)."""
        for part in (self.store, self.registry, self.audit, self.delegation._scopes, self.tool_gateway.issuer.nonces):
            close = getattr(part, "close", None)
            if close is not None:
                close()


def activate_policy(store, *, text=SAMPLE_REQUEST, rules=None, approver=HUMAN):
    """Extract (or take already-confirmed rules) -> draft -> submit -> review -> confirm the hash."""
    extraction = extract_policy(text)
    if rules is None:
        if not extraction.can_create_draft:
            raise ValueError("; ".join(extraction.warnings))
        rules = list(extraction.rules)
    doc, revision = store.create_draft(policy_id=POLICY, task_id=TASK, creator=EXTRACTOR, rules=list(rules))
    doc, revision = store.submit(POLICY, doc.version, expected_revision=revision)
    service = ConfirmationService(store)
    view = service.review(POLICY, doc.version, viewer=approver, warnings=extraction.warnings)
    return service.confirm(
        view.nonce, confirmed_draft_hash=view.draft_hash, approver=approver, authorized_task_id=TASK,
    )


def build_demo(*, small_group=False, clock=None, run_id=None, rules=None, dataset="basic",
               state_dir=None, transport="inprocess") -> DemoSystem:
    """``rules`` lets the web UI run scenarios against the policy a human confirmed there.

    ``dataset`` picks one of ``synthetic_salary.DATASETS``; ``small_group`` replaces it
    with the four-person-department rows used by the small-group case.

    ``state_dir`` keeps policies, the hash-chained audit log, spent token nonces,
    delegation scopes and registry changes in ``state_dir/handofflock.sqlite``.
    Building again on the same directory resumes: the active policy is reused and
    a known ``run_id`` keeps its root scope. ``None`` keeps everything in memory.

    ``transport="http"`` starts the gateways, handlers and keys in a separate
    process (``gateways/service.py``) and returns a ``RemoteSystem`` with the same
    surface; this process then holds only opaque handles. Call ``close()`` when done.
    """
    if transport == "http":
        if clock is not None:
            raise ValueError("a clock cannot be shared with the gateway process")
        from handofflock.gateways.remote import start_service

        return start_service(state_dir=state_dir, run_id=run_id, dataset=dataset,
                             small_group=small_group, rules=rules)
    if transport != "inprocess":
        raise ValueError(f"unknown transport: {transport}")
    if dataset not in DATASETS:
        raise ValueError(f"unknown dataset: {dataset}")
    rows = SMALL_GROUP_ROWS if small_group else DATASETS[dataset].rows
    clock = clock or MutableClock()
    state = None if state_dir is None else str(Path(state_dir) / "handofflock.sqlite")
    if state is not None:
        Path(state_dir).mkdir(parents=True, exist_ok=True)
    barrier = EffectBarrier()
    store = PolicyStore(state or ":memory:", clock=clock)
    store.use_barrier(barrier)
    # Resuming never re-activates anything: a policy revoked before a restart stays revoked.
    resumed = (store.active(TASK) or store.latest(POLICY)) if state is not None and rules is None else None
    policy = resumed or activate_policy(store, rules=rules)
    registry = make_registry(rows=rows, state_path=state)
    registry.use_barrier(barrier)
    audit = AuditLog(state)
    delegation = Delegation(capabilities=CAPABILITIES, role_grants=ROLE_GRANTS,
                            scopes=SqliteScopes(state) if state else None)
    artifacts = ArtifactStore()
    counter = CallCounter()
    handlers = SalaryHandlers(
        rows=rows,
        artifacts=artifacts, registry=registry, counter=counter,
    )
    key = SenderKey()
    sender = SimulatedSender(key=key, artifacts=artifacts)
    engine = PolicyEngine(store=store, registry=registry, delegation=delegation, audit=audit, clock=clock)
    data_gateway = DataGateway(engine=engine, clock=clock, barrier=barrier, handlers={
        ("aggregate", DATASET): handlers.aggregate,
        ("read", DATASET): handlers.read_raw,
        ("resolve_artifact", AGGREGATE): handlers.resolver(AGGREGATE),
        ("resolve_artifact", REPORT): handlers.resolver(REPORT),
    })
    issuer = TokenIssuer(nonces=SqliteNonces(state) if state else None)
    tool_gateway = ToolGateway(engine=engine, clock=clock, issuer=issuer, barrier=barrier,
                               handlers={EMAIL_TOOL: email_handler(sender, key)})
    del key  # only the gateway binding keeps the sender key
    system = DemoSystem(
        store=store, registry=registry, engine=engine, delegation=delegation, artifacts=artifacts,
        sender=sender, handlers=handlers, data_gateway=data_gateway, tool_gateway=tool_gateway,
        handoff_gateway=HandoffGateway(engine=engine, artifacts=artifacts),
        entry=ProtectedEntry(data_gateway=data_gateway, tool_gateway=tool_gateway),
        policy=policy, run_id=run_id or f"run_{uuid4().hex[:12]}", clock=clock,
    )
    root = system.root_context()
    if delegation.has_scope(root.delegation_scope_id):
        return system  # resumed run: the root scope was persisted earlier
    delegation.register_root(Scope(
        scope_id=root.delegation_scope_id, run_id=root.run_id, task_id=TASK, role="analysis_agent",
        policy_id=policy.policy_id, policy_version=policy.version, policy_hash=policy.policy_hash,
        grants=ROOT_GRANTS, denies=ROOT_DENIES,
    ))
    return system
