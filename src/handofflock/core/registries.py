"""Trusted catalog entries used when resolving agent requests."""

from threading import RLock
from typing import Literal

from pydantic import BaseModel, Field

from handofflock.core.models import Classification, SideEffect, StableId, StrictModel


Channel = Literal["email", "webhook", "download"]


class Resource(StrictModel):
    resource_id: StableId
    classification: Classification
    fields: frozenset[StableId]
    kind: Literal["dataset", "artifact"]
    minimum_group_size: int | None = Field(default=None, ge=1, strict=True)
    enabled: bool = True


class Recipient(StrictModel):
    recipient_id: StableId
    channels: frozenset[Channel]
    classifications: frozenset[Classification]
    enabled: bool = True


class Tool(StrictModel):
    tool_id: StableId
    actions: frozenset[StableId]
    side_effect: SideEffect
    parameters: type[BaseModel]
    enabled: bool = True


class Registry:
    """Trusted catalog. Every change bumps ``version`` so gateways can detect it."""

    def __init__(self, *, resources=(), recipients=(), tools=(), state_path=None):
        self._resources = self._index(resources, "resource_id")
        self._recipients = self._index(recipients, "recipient_id")
        self._tools = self._index(tools, "tool_id")
        self._lock = RLock()
        self._version = 1
        self._db = None
        self._barrier = None
        if state_path is not None:
            self._load(state_path)

    def use_barrier(self, barrier):
        """Administrative changes wait for in-flight effects (see core/barrier.py)."""
        self._barrier = barrier

    def _load(self, path):
        """Entries come from trusted code; only enable/disable changes and the version persist,
        so a restart cannot quietly re-enable an offboarded recipient."""
        from handofflock.core.sqlite_state import open_state

        self._db = open_state(path)
        self._lock = self._db.lock
        self._db.execute("CREATE TABLE IF NOT EXISTS registry_overrides ("
                         "kind TEXT NOT NULL, identifier TEXT NOT NULL, enabled INTEGER NOT NULL, "
                         "PRIMARY KEY (kind, identifier))")
        self._db.execute("CREATE TABLE IF NOT EXISTS registry_meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL)")
        self._version = 0
        self._sync()

    def _stored_version(self):
        rows = self._db.query("SELECT value FROM registry_meta WHERE key = 'version'")
        return rows[0][0] if rows else 1

    def _sync(self):
        """Pick up changes another process made to the same state file."""
        if self._db is None:
            return
        with self._lock:
            stored = self._stored_version()
            if stored == self._version:
                return
            for kind, identifier, enabled in self._db.query(
                    "SELECT kind, identifier, enabled FROM registry_overrides"):
                table = self._table(kind)
                if identifier in table:
                    table[identifier] = table[identifier].model_copy(update={"enabled": bool(enabled)})
            self._version = stored

    def _table(self, kind):
        return {"resource": self._resources, "recipient": self._recipients, "tool": self._tools}[kind]

    @property
    def version(self) -> int:
        with self._lock:
            self._sync()
            return self._version

    def set_enabled(self, kind: Literal["resource", "recipient", "tool"], identifier, enabled: bool):
        """Trusted administrative change, e.g. disabling a recipient after a decision."""
        from contextlib import nullcontext

        table = self._table(kind)
        with self._barrier.exclusive() if self._barrier else nullcontext(), self._lock:
            if identifier not in table:
                raise KeyError(identifier)
            if self._db is not None:
                with self._db.transaction():
                    self._db.execute("INSERT OR REPLACE INTO registry_overrides VALUES (?, ?, ?)",
                                     (kind, identifier, int(bool(enabled))))
                    self._db.execute("INSERT OR REPLACE INTO registry_meta VALUES ('version', ?)",
                                     (self._stored_version() + 1,))
                self._sync()
                return
            table[identifier] = table[identifier].model_copy(update={"enabled": bool(enabled)})
            self._version += 1

    def close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    @staticmethod
    def _index(entries, identity):
        result = {}
        for entry in entries:
            key = getattr(entry, identity)
            if key in result:
                raise ValueError("Duplicate registry ID")
            result[key] = entry
        return result

    def resource(self, resource_id):
        self._sync()
        return self._resources.get(resource_id)

    def recipient(self, recipient_id):
        self._sync()
        return self._recipients.get(recipient_id)

    def tool(self, tool_id):
        self._sync()
        return self._tools.get(tool_id)
