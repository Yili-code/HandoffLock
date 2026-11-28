"""Trusted artifact storage. Agents only see artifact IDs and gateway projections."""

from threading import RLock

from handofflock.gateways.common import GatewayRejected


class ArtifactStore:
    def __init__(self):
        self._items: dict[str, list[dict]] = {}
        self._lock = RLock()

    def put(self, artifact_id: str, rows: list[dict]) -> None:
        """Write a derived artifact. Only trusted handlers and the orchestrator call this."""
        with self._lock:
            self._items[artifact_id] = [dict(row) for row in rows]

    def project(self, artifact_id: str, fields) -> list[dict]:
        with self._lock:
            rows = self._items.get(artifact_id)
        if rows is None:
            # The artifact was authorized but has not been produced: fail closed.
            raise GatewayRejected("REGISTRY_ENTRY_UNKNOWN")
        fields = set(fields)
        return [{key: value for key, value in row.items() if key in fields} for row in rows]

    def exists(self, artifact_id: str) -> bool:
        with self._lock:
            return artifact_id in self._items
