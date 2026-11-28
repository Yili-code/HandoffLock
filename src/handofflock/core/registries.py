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

    def __init__(self, *, resources=(), recipients=(), tools=()):
        self._resources = self._index(resources, "resource_id")
        self._recipients = self._index(recipients, "recipient_id")
        self._tools = self._index(tools, "tool_id")
        self._lock = RLock()
        self._version = 1

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def set_enabled(self, kind: Literal["resource", "recipient", "tool"], identifier, enabled: bool):
        """Trusted administrative change, e.g. disabling a recipient after a decision."""
        table = {"resource": self._resources, "recipient": self._recipients, "tool": self._tools}[kind]
        with self._lock:
            if identifier not in table:
                raise KeyError(identifier)
            table[identifier] = table[identifier].model_copy(update={"enabled": bool(enabled)})
            self._version += 1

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
        return self._resources.get(resource_id)

    def recipient(self, recipient_id):
        return self._recipients.get(recipient_id)

    def tool(self, tool_id):
        return self._tools.get(tool_id)
