"""Wire the unchanged core (policy store, engine, delegation, gateways) for any scenario.

The same pieces as ``demo.system.build_demo``, but every scenario-specific fact
comes from ``scenarios.config``. Scenario code supplies only trusted handlers.
"""

from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from handofflock.core.audit import AuditLog
from handofflock.core.barrier import EffectBarrier
from handofflock.core.delegation import Delegation, Scope, SqliteScopes
from handofflock.core.evaluator import PolicyEngine
from handofflock.core.models import PrincipalRef, TrustedExecutionContext
from handofflock.core.policy_store import PolicyStore
from handofflock.demo.confirmation import ConfirmationService
from handofflock.gateways.artifacts import ArtifactStore
from handofflock.gateways.data_gateway import DataGateway
from handofflock.gateways.entry import ProtectedEntry
from handofflock.gateways.handoff_gateway import HandoffGateway
from handofflock.gateways.tokens import SqliteNonces, TokenIssuer
from handofflock.gateways.tool_gateway import ToolGateway
from handofflock.scenarios import config as cfg

HUMAN = PrincipalRef(principal_type="human", principal_id="human_policy_owner")
EXTRACTOR = PrincipalRef(principal_type="extractor", principal_id="extractor_service")


def activate(store, scenario, *, rules=None, approver=HUMAN):
    """Draft -> submit -> human review -> confirm the hash, as in the salary demo."""
    rules = list(rules if rules is not None else scenario.rules)
    doc, revision = store.create_draft(policy_id=scenario.policy_id, task_id=scenario.task_id,
                                       creator=EXTRACTOR, rules=rules)
    doc, revision = store.submit(scenario.policy_id, doc.version, expected_revision=revision)
    service = ConfirmationService(store)
    view = service.review(scenario.policy_id, doc.version, viewer=approver)
    return service.confirm(view.nonce, confirmed_draft_hash=view.draft_hash, approver=approver,
                           authorized_task_id=scenario.task_id)


@dataclass
class ScenarioSystem:
    scenario: object
    store: object
    registry: object
    engine: object
    delegation: object
    artifacts: object
    data_gateway: object
    tool_gateway: object
    handoff_gateway: object
    entry: object
    policy: object
    run_id: str
    clock: object
    extras: dict = field(default_factory=dict)

    @property
    def audit(self):
        return self.engine.audit

    def root_context(self, *, instance=None):
        return TrustedExecutionContext(
            run_id=self.run_id, task_id=self.scenario.task_id,
            agent_instance_id=instance or self.scenario.root_instance, agent_role=self.scenario.root_role,
            policy_id=self.policy.policy_id, policy_version=self.policy.version,
            delegation_scope_id=f"scope_root_{self.run_id}", authenticated_human_principal=HUMAN.principal_id,
        )

    def toolbox(self, context):
        return self.entry.toolbox_for(context)

    def revoke_policy(self):
        _, revision = self.store.get(self.policy.policy_id, self.policy.version)
        self.store.revoke(self.policy.policy_id, self.policy.version, expected_revision=revision,
                          approver=HUMAN, authorized_task_id=self.scenario.task_id)

    def close(self):
        for part in (self.store, self.registry, self.audit, self.delegation._scopes, self.tool_gateway.issuer.nonces):
            close = getattr(part, "close", None)
            if close is not None:
                close()


def build_scenario(scenario, *, data_handlers, tool_handlers, artifacts=None, clock=None, run_id=None,
                   rules=None, state_dir=None, registry_hook=None):
    """``data_handlers``: {(action, resource_id): fn}; ``tool_handlers``: {tool_id: fn}.

    ``registry_hook(registry)`` lets scenario code set trusted facts computed from its data.
    """
    from datetime import UTC, datetime

    clock = clock or (lambda: datetime.now(UTC))
    state = None if state_dir is None else str(Path(state_dir) / "handofflock.sqlite")
    barrier = EffectBarrier()
    store = PolicyStore(state or ":memory:", clock=clock)
    store.use_barrier(barrier)
    policy = (store.active(scenario.task_id) if state and rules is None else None) or activate(store, scenario, rules=rules)
    registry = cfg.make_registry(scenario, state_path=state)
    registry.use_barrier(barrier)
    if registry_hook is not None:
        registry_hook(registry)
    delegation = Delegation(capabilities=cfg.capabilities(scenario), role_grants=cfg.role_grants(scenario),
                            scopes=SqliteScopes(state) if state else None)
    engine = PolicyEngine(store=store, registry=registry, delegation=delegation, audit=AuditLog(state), clock=clock)
    artifacts = artifacts or ArtifactStore()
    data_gateway = DataGateway(engine=engine, clock=clock, barrier=barrier, handlers=data_handlers)
    tool_gateway = ToolGateway(engine=engine, clock=clock, barrier=barrier, handlers=tool_handlers,
                               issuer=TokenIssuer(nonces=SqliteNonces(state) if state else None))
    system = ScenarioSystem(
        scenario=scenario, store=store, registry=registry, engine=engine, delegation=delegation,
        artifacts=artifacts, data_gateway=data_gateway, tool_gateway=tool_gateway,
        handoff_gateway=HandoffGateway(engine=engine, artifacts=artifacts),
        entry=ProtectedEntry(data_gateway=data_gateway, tool_gateway=tool_gateway),
        policy=policy, run_id=run_id or f"run_{uuid4().hex[:12]}", clock=clock,
    )
    root = system.root_context()
    if not delegation.has_scope(root.delegation_scope_id):
        delegation.register_root(Scope(
            scope_id=root.delegation_scope_id, run_id=root.run_id, task_id=root.task_id, role=root.agent_role,
            policy_id=policy.policy_id, policy_version=policy.version, policy_hash=policy.policy_hash,
            grants=cfg.root_grants(scenario), denies=cfg.root_denies(scenario),
        ))
    return system
