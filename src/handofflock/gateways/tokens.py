"""Short-lived, single-use decision tokens bound to one normalized request.

The signing key never leaves the gateway process. Agents may hold a token, but
cannot mint, extend, or re-target one: any change breaks the HMAC signature.
"""

import hashlib
import hmac
import json
import secrets
from dataclasses import asdict, dataclass
from datetime import datetime
from threading import RLock


class TokenRejected(ValueError):
    """Raised with a stable reason code when a token cannot authorize an effect."""


@dataclass(frozen=True)
class DecisionClaims:
    decision_id: str
    nonce: str
    run_id: str
    task_id: str
    agent_instance_id: str
    agent_role: str
    policy_id: str
    policy_version: int
    policy_hash: str
    delegation_scope_id: str
    scope_hash: str
    registry_version: int
    request_digest: str
    reason_codes: tuple[str, ...]
    issued_at: str
    expires_at: str


@dataclass(frozen=True)
class DecisionToken:
    claims: DecisionClaims
    signature: str

    def __repr__(self) -> str:  # keep signatures and nonces out of logs
        return f"DecisionToken(decision_id={self.claims.decision_id!r})"


class MemoryNonces:
    """Spent nonces kept for the life of the process."""

    def __init__(self):
        self._spent: set[str] = set()

    def spent(self, nonce: str) -> bool:
        return nonce in self._spent

    def spend(self, nonce: str, *, before_commit=None) -> bool:
        """Mark ``nonce`` spent; False if it already was. ``before_commit`` runs first."""
        if nonce in self._spent:
            return False
        if before_commit is not None:
            before_commit()
        self._spent.add(nonce)
        return True


class SqliteNonces:
    """Spent nonces in SQLite: survive a restart and are shared by every process
    that opens the same file. The primary key makes a second spend impossible."""

    def __init__(self, path):
        from handofflock.core.sqlite_state import open_state

        self._db = open_state(path)
        self.lock = self._db.lock
        self._db.execute("CREATE TABLE IF NOT EXISTS spent_nonces (nonce TEXT PRIMARY KEY)")

    def spent(self, nonce: str) -> bool:
        return bool(self._db.query("SELECT 1 FROM spent_nonces WHERE nonce = ?", (nonce,)))

    def spend(self, nonce: str, *, before_commit=None) -> bool:
        import sqlite3

        try:
            with self._db.transaction():
                self._db.execute("INSERT INTO spent_nonces (nonce) VALUES (?)", (nonce,))
                if before_commit is not None:
                    before_commit()
        except sqlite3.IntegrityError:
            return False
        return True

    def close(self):
        self._db.close()


class TokenIssuer:
    def __init__(self, *, key: bytes | None = None, nonces=None):
        self._key = key or secrets.token_bytes(32)
        self._nonces = nonces or MemoryNonces()
        self._lock = getattr(self._nonces, "lock", None) or RLock()

    @property
    def nonces(self):
        return self._nonces

    def _sign(self, claims: DecisionClaims) -> str:
        body = json.dumps(asdict(claims), sort_keys=True, separators=(",", ":")).encode()
        return hmac.new(self._key, body, hashlib.sha256).hexdigest()

    def issue(self, **claims) -> DecisionToken:
        claims = DecisionClaims(nonce=secrets.token_urlsafe(16), **claims)
        return DecisionToken(claims, self._sign(claims))

    def verify(self, token, *, context, request_digest: str, now: datetime) -> DecisionClaims:
        """Check signature, caller binding, expiry, digest and single use (read-only)."""
        if not isinstance(token, DecisionToken) or not isinstance(token.claims, DecisionClaims):
            raise TokenRejected("UNTRUSTED_AUTHORITY_FIELD")
        claims = token.claims
        if not hmac.compare_digest(self._sign(claims), str(token.signature)):
            raise TokenRejected("UNTRUSTED_AUTHORITY_FIELD")
        binding = (
            claims.run_id, claims.task_id, claims.agent_instance_id, claims.agent_role,
            claims.policy_id, claims.policy_version, claims.delegation_scope_id,
        )
        if binding != (
            context.run_id, context.task_id, context.agent_instance_id, context.agent_role,
            context.policy_id, context.policy_version, context.delegation_scope_id,
        ):
            raise TokenRejected("UNTRUSTED_AUTHORITY_FIELD")
        if now >= datetime.fromisoformat(claims.expires_at):
            raise TokenRejected("DECISION_EXPIRED")
        if not hmac.compare_digest(claims.request_digest, request_digest):
            raise TokenRejected("REQUEST_DIGEST_MISMATCH")
        with self._lock:
            if self._nonces.spent(claims.nonce):
                # A spent single-use decision behaves like an expired one.
                raise TokenRejected("DECISION_EXPIRED")
        return claims

    def consume(self, claims: DecisionClaims, *, before_consume=None) -> None:
        """Atomically mark the nonce used; ``before_consume`` runs inside the same step,
        and if it raises the nonce stays unspent."""
        with self._lock:
            if not self._nonces.spend(claims.nonce, before_commit=before_consume):
                raise TokenRejected("DECISION_EXPIRED")
