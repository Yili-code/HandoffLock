"""Shared SQLite state for ``build_demo(state_dir=...)``.

Within one process every persistent component (audit log, spent nonces,
delegation scopes, registry changes) opens the same ``StateDB`` for a file,
so they share one connection and one lock. A write that nests another (a
child scope and its audit event; a spent nonce and its effect_intent event)
becomes one transaction: both land or neither does. Separate processes open
their own connection, and ``BEGIN IMMEDIATE`` serializes their writes.

Lock order: always take ``StateDB.lock`` before any component lock. Components
in persistent mode use ``StateDB.lock`` as their own lock, which keeps it so.
"""

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import Lock, RLock


def connect(path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=10)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    return db


class StateDB:
    def __init__(self, path, key):
        self.db = connect(path)
        self.lock = RLock()
        self._key = key
        self._depth = 0
        self._users = 0

    def query(self, sql, params=()) -> list[tuple]:
        with self.lock:
            return self.db.execute(sql, params).fetchall()

    def execute(self, sql, params=()) -> None:
        with self.lock:
            self.db.execute(sql, params)

    @contextmanager
    def transaction(self):
        """Outermost call: BEGIN IMMEDIATE ... COMMIT. Nested calls: a savepoint."""
        with self.lock:
            name = f"sp{self._depth}"
            self.db.execute("BEGIN IMMEDIATE" if self._depth == 0 else f"SAVEPOINT {name}")
            self._depth += 1
            try:
                yield self
            except BaseException:
                self._depth -= 1
                if self._depth == 0:
                    self.db.execute("ROLLBACK")
                else:
                    self.db.execute(f"ROLLBACK TO {name}")
                    self.db.execute(f"RELEASE {name}")
                raise
            self._depth -= 1
            self.db.execute("COMMIT" if self._depth == 0 else f"RELEASE {name}")

    def close(self):
        with _open_lock:
            self._users -= 1
            if self._users == 0:
                _open.pop(self._key, None)
                with self.lock:
                    self.db.close()


_open: dict[str, StateDB] = {}
_open_lock = Lock()


def open_state(path) -> StateDB:
    """The process-wide StateDB for ``path``; call ``close()`` once per open."""
    key = str(Path(path).resolve())
    with _open_lock:
        state = _open.get(key)
        if state is None:
            state = _open[key] = StateDB(path, key)
        state._users += 1
        return state
