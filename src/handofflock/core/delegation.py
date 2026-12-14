"""Typed delegation bounds and immutable run-scoped grants."""

from threading import RLock
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, field_validator

from handofflock.core.digests import digest
from handofflock.core.models import Classification, Sha256, SideEffect, StableId, StrictModel
from handofflock.core.registries import Channel


CLASSIFICATION_RANK = {value: index for index, value in enumerate(Classification)}
SIDE_EFFECT_RANK = {value: index for index, value in enumerate(SideEffect)}
DATA_ACTIONS = frozenset({"read", "aggregate", "resolve_artifact"})


class Capability(StrictModel):
    action: Literal["read", "aggregate", "resolve_artifact", "invoke", "send_report"]
    resource_id: StableId | None = None
    tool_id: StableId | None = None
    recipient_id: StableId | None = None
    channel: Channel | None = None
    allowed_fields: frozenset[StableId] = frozenset()
    denied_fields: frozenset[StableId] = frozenset()
    group_by_fields: frozenset[StableId] = frozenset()
    access_mode: Literal["aggregate_only", "raw_allowed"] = "aggregate_only"
    min_group_size: int = Field(default=1, ge=1, strict=True)
    max_classification: Classification = Classification.PUBLIC
    max_side_effect: SideEffect = SideEffect.NONE
    requires_approval: bool = False
    # (parameter, ceiling) pairs. On a grant they cap integer tool parameters; on a
    # request built from an ``invoke`` they hold the integer values actually asked for.
    parameter_limits: frozenset[tuple[StableId, Annotated[int, Field(ge=0, strict=True)]]] = frozenset()

    @field_validator("parameter_limits")
    @classmethod
    def one_limit_per_parameter(cls, value):
        names = [name for name, _ in value]
        if len(names) != len(set(names)):
            raise ValueError("parameter_limits must name each parameter once")
        return value

    def limits_within(self, parent: "Capability") -> bool:
        """Every ceiling the parent sets is also set here, no higher."""
        mine = dict(self.parameter_limits)
        return all(name in mine and mine[name] <= ceiling for name, ceiling in parent.parameter_limits)

    def is_subset_of(self, parent: "Capability") -> bool:
        return (
            (self.action, self.resource_id, self.tool_id, self.recipient_id, self.channel)
            == (parent.action, parent.resource_id, parent.tool_id, parent.recipient_id, parent.channel)
            and self.allowed_fields <= parent.allowed_fields
            and self.denied_fields >= parent.denied_fields
            and self.group_by_fields <= parent.group_by_fields
            and (self.access_mode == "aggregate_only" or parent.access_mode == "raw_allowed")
            and self.min_group_size >= parent.min_group_size
            and CLASSIFICATION_RANK[self.max_classification] <= CLASSIFICATION_RANK[parent.max_classification]
            and SIDE_EFFECT_RANK[self.max_side_effect] <= SIDE_EFFECT_RANK[parent.max_side_effect]
            and (self.requires_approval or not parent.requires_approval)
            and self.limits_within(parent)
        )


class Scope(StrictModel):
    scope_id: StableId
    run_id: StableId
    task_id: StableId
    role: StableId
    policy_id: StableId
    policy_version: int = Field(ge=1, strict=True)
    policy_hash: Sha256
    grants: tuple[Capability, ...]
    denies: frozenset[Capability] = frozenset()

    def fingerprint(self):
        def normalized(capability):
            payload = capability.model_dump(mode="json")
            for key in ("allowed_fields", "denied_fields", "group_by_fields", "parameter_limits"):
                payload[key].sort()
            return payload

        return digest({
            "scope": self.model_dump(mode="json", exclude={"grants", "denies"}),
            "grants": sorted(digest(normalized(item)) for item in self.grants),
            "denies": sorted(digest(normalized(item)) for item in self.denies),
        })


def matches_boundary(request: Capability, rule: Capability) -> bool:
    return (
        (request.action, request.resource_id, request.tool_id, request.recipient_id, request.channel)
        == (rule.action, rule.resource_id, rule.tool_id, rule.recipient_id, rule.channel)
        and (not rule.allowed_fields or bool(request.allowed_fields & rule.allowed_fields))
    )


def covers_operation(bound: Capability, request: Capability) -> bool:
    return (
        not bound.denied_fields.intersection(request.allowed_fields)
        and request.model_copy(update={
            "denied_fields": bound.denied_fields,
            "requires_approval": bound.requires_approval,
        }).is_subset_of(bound)
    )


class MemoryScopes:
    def __init__(self):
        self._items: dict[str, Scope] = {}

    def get(self, scope_id):
        return self._items.get(scope_id)

    def add(self, scope, before_commit=None):
        if scope.scope_id in self._items:
            raise ValueError("Scope ID already exists")
        if before_commit is not None:
            before_commit()
        self._items[scope.scope_id] = scope

    def all(self):
        return tuple(self._items.values())


class SqliteScopes:
    """Scopes survive a restart, so a child context issued before it stays valid
    (and an unknown one stays unknown). Rows are only ever inserted."""

    def __init__(self, path):
        from handofflock.core.sqlite_state import open_state

        self._db = open_state(path)
        self.lock = self._db.lock
        self._db.execute("CREATE TABLE IF NOT EXISTS delegation_scopes (scope_id TEXT PRIMARY KEY, body TEXT NOT NULL)")

    def get(self, scope_id):
        rows = self._db.query("SELECT body FROM delegation_scopes WHERE scope_id = ?", (scope_id,))
        return Scope.model_validate_json(rows[0][0]) if rows else None

    def add(self, scope, before_commit=None):
        import sqlite3

        try:
            with self._db.transaction():
                self._db.execute("INSERT INTO delegation_scopes (scope_id, body) VALUES (?, ?)",
                                 (scope.scope_id, scope.model_dump_json()))
                if before_commit is not None:
                    before_commit()
        except sqlite3.IntegrityError as error:
            raise ValueError("Scope ID already exists") from error

    def all(self):
        return tuple(Scope.model_validate_json(body)
                     for (body,) in self._db.query("SELECT body FROM delegation_scopes ORDER BY rowid"))

    def close(self):
        self._db.close()


class Delegation:
    def __init__(self, *, capabilities, role_grants, id_factory=lambda: uuid4().hex, scopes=None):
        self._capabilities = dict(capabilities)
        self._role_grants = {role: tuple(grants) for role, grants in role_grants.items()}
        self._scopes = scopes or MemoryScopes()
        self._lock = getattr(self._scopes, "lock", None) or RLock()
        self._id_factory = id_factory

    def register_root(self, scope: Scope) -> None:
        self._save(scope)

    def has_scope(self, scope_id) -> bool:
        with self._lock:
            return self._scopes.get(scope_id) is not None

    def scopes(self) -> tuple[Scope, ...]:
        with self._lock:
            return self._scopes.all()

    def _save(self, scope, before_save=None):
        with self._lock:
            self._scopes.add(scope, before_save)

    def knows_role(self, role):
        return role in self._role_grants

    def resolve(self, context, policy) -> Scope | None:
        with self._lock:
            scope = self._scopes.get(context.delegation_scope_id)
        if scope is None or (
            scope.run_id, scope.task_id, scope.role, scope.policy_id, scope.policy_version, scope.policy_hash
        ) != (
            context.run_id, context.task_id, context.agent_role,
            policy.policy_id, policy.version, policy.policy_hash,
        ):
            return None
        return scope

    def authorization_bounds(self, scope, request):
        """Return the matching scope/role grant pairs or an empty collection."""
        if any(matches_boundary(request, deny) for deny in scope.denies):
            return ()
        return tuple(
            (grant, role_grant)
            for grant in scope.grants
            for role_grant in self._role_grants.get(scope.role, ())
            if covers_operation(grant, request) and covers_operation(role_grant, request)
        )

    def prepare_child(self, parent, target_role, requested_ids):
        if not requested_ids or len(requested_ids) != len(set(requested_ids)):
            return None
        requested = tuple(self._capabilities.get(key) for key in requested_ids)
        target = self._role_grants.get(target_role, ())
        for grant in requested:
            if (
                grant is None
                or not any(grant.is_subset_of(item) for item in parent.grants)
                or not any(grant.is_subset_of(item) for item in target)
                or any(matches_boundary(grant, item) for item in parent.denies)
            ):
                return None
        # Denies are passed as objects: dumping a frozenset of models yields unhashable dicts.
        return Scope(
            **parent.model_dump(exclude={"scope_id", "role", "grants", "denies"}),
            denies=parent.denies,
            scope_id=f"scope_{self._id_factory()}", role=target_role, grants=requested,
        )

    def persist_child(self, child, *, before_save):
        self._save(child, before_save)
