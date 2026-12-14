"""Metadata-only audit storage for policy decisions, hash-chained.

Each event is stored with the hash of the event before it, so editing,
deleting or reordering any stored event breaks ``verify()`` from that point
on. With a ``path`` the log is an append-only SQLite table that survives a
restart; without one it stays in memory, as before.
"""

import hashlib
import json
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from threading import RLock

from handofflock.core.sqlite_state import open_state


GENESIS = "sha256:" + "0" * 64


@dataclass(frozen=True)
class AuditEvent:
    decision_id: str
    occurred_at: datetime
    run_id: str
    task_id: str
    agent_role: str
    policy_id: str | None
    policy_version: int | None
    policy_hash: str | None
    scope_hash: str | None
    action: str | None
    resource_id: str | None
    tool_id: str | None
    recipient_id: str | None
    target_role: str | None
    decision: str
    reason_codes: tuple[str, ...]
    request_digest: str
    child_scope_id: str | None = None
    effect_status: str = "not_executed"


def event_json(event: AuditEvent) -> str:
    data = asdict(event)
    data["occurred_at"] = event.occurred_at.isoformat()
    data["reason_codes"] = list(event.reason_codes)
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def event_from_json(text: str) -> AuditEvent:
    data = json.loads(text)
    data["occurred_at"] = datetime.fromisoformat(data["occurred_at"])
    data["reason_codes"] = tuple(data["reason_codes"])
    return AuditEvent(**{field.name: data[field.name] for field in fields(AuditEvent)})


def chain_hash(previous: str, body: str) -> str:
    return "sha256:" + hashlib.sha256(f"{previous}\n{body}".encode("utf-8")).hexdigest()


class AuditLog:
    def __init__(self, path=None):
        self._events = []
        self._bodies = []
        self._head = GENESIS
        self._lock = RLock()
        self._db = None
        if path is not None:
            self._db = open_state(path)
            self._lock = self._db.lock
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS audit_events ("
                "seq INTEGER PRIMARY KEY, body TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL)"
            )
            problems = self.verify()
            if problems:
                self.close()
                # Never extend a chain that was already altered.
                raise ValueError(f"audit chain is broken: {problems[0]}")
            for body, digest_value in self._db.query("SELECT body, hash FROM audit_events ORDER BY seq"):
                self._events.append(event_from_json(body))
                self._bodies.append(body)
                self._head = digest_value

    @property
    def head(self) -> str:
        with self._lock:
            self._catch_up()
            return self._head

    def _catch_up(self):
        """Take in events another process appended to the same file; they must
        continue this log's chain, or the log refuses to go on."""
        if self._db is None:
            return
        rows = self._db.query("SELECT seq, body, prev_hash, hash FROM audit_events WHERE seq > ? ORDER BY seq",
                              (len(self._events),))
        for seq, body, prev_hash, digest_value in rows:
            if seq != len(self._events) + 1 or prev_hash != self._head or chain_hash(prev_hash, body) != digest_value:
                raise RuntimeError(f"audit chain is broken at event {seq}")
            self._events.append(event_from_json(body))
            self._bodies.append(body)
            self._head = digest_value

    def append(self, event: AuditEvent) -> None:
        body = event_json(event)
        with self._lock:
            if self._db is None:
                self._head = chain_hash(self._head, body)
                self._events.append(event)
                self._bodies.append(body)
                return
            with self._db.transaction():
                self._catch_up()
                new_head = chain_hash(self._head, body)
                self._db.execute(
                    "INSERT INTO audit_events (seq, body, prev_hash, hash) VALUES (?, ?, ?, ?)",
                    (len(self._events) + 1, body, self._head, new_head),
                )
            self._events.append(event)
            self._bodies.append(body)
            self._head = new_head

    def snapshot(self) -> tuple[AuditEvent, ...]:
        with self._lock:
            self._catch_up()
            return tuple(self._events)

    def verify(self) -> list[str]:
        """Recompute the chain from stored data. Empty list means intact."""
        with self._lock:
            if self._db is None:
                rows, previous = [], GENESIS
                for seq, body in enumerate(self._bodies, start=1):
                    current = chain_hash(previous, body)
                    rows.append((seq, body, previous, current))
                    previous = current
            else:
                rows = self._db.query("SELECT seq, body, prev_hash, hash FROM audit_events ORDER BY seq")
        previous = GENESIS
        for expected, (seq, body, prev_hash, digest_value) in enumerate(rows, start=1):
            if seq != expected:
                return [f"event {expected}: missing or reordered (found seq {seq})"]
            if prev_hash != previous:
                return [f"event {seq}: previous hash does not match"]
            if chain_hash(previous, body) != digest_value:
                return [f"event {seq}: content was changed"]
            previous = digest_value
        return []

    def close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None
