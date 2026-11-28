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


class TokenIssuer:
    def __init__(self, *, key: bytes | None = None):
        self._key = key or secrets.token_bytes(32)
        self._consumed: set[str] = set()
        self._lock = RLock()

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
            if claims.nonce in self._consumed:
                # A spent single-use decision behaves like an expired one.
                raise TokenRejected("DECISION_EXPIRED")
        return claims

    def consume(self, claims: DecisionClaims, *, before_consume=None) -> None:
        """Atomically mark the nonce used; ``before_consume`` runs inside the lock."""
        with self._lock:
            if claims.nonce in self._consumed:
                raise TokenRejected("DECISION_EXPIRED")
            if before_consume is not None:
                before_consume()
            self._consumed.add(claims.nonce)
