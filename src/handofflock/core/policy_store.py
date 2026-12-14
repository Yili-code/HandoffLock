"""SQLite-backed policy lifecycle; callers supply authenticated principals."""

import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import RLock

from pydantic import TypeAdapter

from handofflock.core.digests import digest
from handofflock.core.models import Activation, PolicyDocument, PolicyRule, PrincipalRef


class PolicyConflict(ValueError):
    """The requested lifecycle transition does not match current state."""


def _policy_spec(task_id, rules):
    typed_rules = TypeAdapter(list[PolicyRule]).validate_python([
        rule.model_dump(mode="json") if hasattr(rule, "model_dump") else rule
        for rule in rules
    ])
    return {
        "schema_version": "1.0", "task_id": task_id,
        "rules": [rule.model_dump(mode="json") for rule in typed_rules],
    }


class PolicyStore:
    def __init__(self, path=":memory:", *, clock=lambda: datetime.now(UTC)):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = RLock()
        self._clock = clock
        self._barrier = None
        with self._db:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS policies (
                    policy_id TEXT NOT NULL, version INTEGER NOT NULL,
                    task_id TEXT NOT NULL, state TEXT NOT NULL,
                    revision INTEGER NOT NULL, document TEXT NOT NULL,
                    PRIMARY KEY (policy_id, version)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_policy_per_task
                    ON policies(task_id) WHERE state = 'active';
            """)

    def use_barrier(self, barrier):
        """Activation and revocation wait for in-flight effects (core/barrier.py)."""
        self._barrier = barrier

    def _change(self):
        """Exclusive side of the effect barrier, taken before the store lock."""
        from contextlib import nullcontext

        return self._barrier.exclusive() if self._barrier is not None else nullcontext()

    def close(self):
        with self._lock:
            self._db.close()

    @contextmanager
    def _transaction(self):
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            yield

    def _read(self, query, values):
        with self._lock:
            row = self._db.execute(query, values).fetchone()
        if row is None:
            return None
        return PolicyDocument.model_validate_json(row[0]), row[1]

    def get(self, policy_id, version):
        return self._read(
            "SELECT document, revision FROM policies WHERE policy_id = ? AND version = ?",
            (policy_id, version),
        )

    def latest(self, policy_id):
        """Highest version of ``policy_id`` in any state, or None."""
        row = self._read(
            "SELECT document, revision FROM policies WHERE policy_id = ? ORDER BY version DESC LIMIT 1",
            (policy_id,),
        )
        return row[0] if row else None

    def active(self, task_id):
        row = self._read(
            "SELECT document, revision FROM policies WHERE task_id = ? AND state = 'active'",
            (task_id,),
        )
        return row[0] if row else None

    def create_draft(self, *, policy_id, task_id, creator: PrincipalRef, rules):
        spec = _policy_spec(task_id, rules)
        with self._transaction():
            latest = self._db.execute(
                "SELECT version, task_id FROM policies WHERE policy_id = ? ORDER BY version DESC",
                (policy_id,),
            ).fetchone()
            if latest and latest[1] != task_id:
                raise PolicyConflict("Policy ID already belongs to another task")
            previous = latest[0] if latest else None
            draft = PolicyDocument(
                **spec, policy_id=policy_id, version=1 if previous is None else previous + 1,
                parent_version=previous, state="draft", created_by=creator, created_at=self._clock(),
                draft_hash=digest(spec, policy=True), policy_hash=None, activation=None,
            )
            self._db.execute(
                "INSERT INTO policies VALUES (?, ?, ?, ?, ?, ?)",
                (policy_id, draft.version, task_id, draft.state, 1, draft.model_dump_json()),
            )
            return draft, 1

    def _require(self, policy_id, version, state, expected_revision):
        row = self.get(policy_id, version)
        if row is None or row[0].state != state or row[1] != expected_revision:
            raise PolicyConflict("Policy state or revision changed")
        return row[0]

    def _write(self, doc, revision, **changes):
        updated = PolicyDocument.model_validate(doc.model_dump() | changes)
        self._db.execute(
            "UPDATE policies SET state = ?, revision = ?, document = ? "
            "WHERE policy_id = ? AND version = ?",
            (updated.state, revision, updated.model_dump_json(), updated.policy_id, updated.version),
        )
        return updated, revision

    def submit(self, policy_id, version, *, expected_revision):
        with self._transaction():
            doc = self._require(policy_id, version, "draft", expected_revision)
            return self._write(doc, expected_revision + 1, state="pending_confirmation")

    def edit_draft(self, policy_id, version, *, expected_revision, rules):
        with self._transaction():
            doc = self._require(policy_id, version, "draft", expected_revision)
            spec = _policy_spec(doc.task_id, rules)
            return self._write(
                doc, expected_revision + 1, rules=spec["rules"],
                draft_hash=digest(spec, policy=True),
            )

    def activate(
        self, policy_id, version, *, expected_revision, confirmed_hash,
        approver: PrincipalRef, authorized_task_id: str,
        expected_active: tuple[str, int] | None,
    ):
        if approver.principal_type != "human":
            raise PermissionError("Activation requires a trusted human approver")
        with self._change(), self._transaction():
            doc = self._require(policy_id, version, "pending_confirmation", expected_revision)
            if doc.task_id != authorized_task_id:
                raise PermissionError("Approver is not authorized for the policy task")
            if doc.draft_hash != confirmed_hash:
                raise PolicyConflict("Confirmed draft hash differs")
            active = self.active(doc.task_id)
            if expected_active != ((active.policy_id, active.version) if active else None):
                raise PolicyConflict("Active policy changed since confirmation")
            newer = self._db.execute(
                "SELECT 1 FROM policies WHERE policy_id = ? AND version > ? "
                "AND state IN ('active', 'superseded', 'revoked')", (policy_id, version)
            ).fetchone()
            if newer:
                raise PolicyConflict("A newer version has already been activated")
            if active:
                _, active_revision = self.get(active.policy_id, active.version)
                self._write(active, active_revision + 1, state="superseded")
            activation = Activation(
                approved_by=approver, approved_at=self._clock(), confirmed_draft_hash=confirmed_hash,
            )
            data = doc.model_dump(mode="json")
            del data["policy_hash"]
            data.update(state="active", activation=activation.model_dump(mode="json"))
            return self._write(
                doc, expected_revision + 1, state="active", activation=activation,
                policy_hash=digest(data, policy=True),
            )

    def revoke(self, policy_id, version, *, expected_revision, approver, authorized_task_id):
        if approver.principal_type != "human":
            raise PermissionError("Revocation requires a trusted human approver")
        with self._change(), self._transaction():
            doc = self._require(policy_id, version, "active", expected_revision)
            if doc.task_id != authorized_task_id:
                raise PermissionError("Approver is not authorized for the policy task")
            return self._write(doc, expected_revision + 1, state="revoked")
