"""Human confirmation flow: show the canonical draft, then activate on an exact hash.

The service issues a single-use nonce per review. Activation succeeds only when
the same human who reviewed the draft confirms the displayed hash with that
nonce. The caller is responsible for authenticating the human (the demo uses a
fixed local identity); agents never get a reference to this service.
"""

import json
import secrets
from dataclasses import dataclass
from threading import RLock

from handofflock.core.models import PrincipalRef


@dataclass(frozen=True)
class ConfirmationView:
    policy_id: str
    version: int
    task_id: str
    draft_hash: str
    canonical_rules: str
    added_rules: tuple[str, ...]
    removed_rules: tuple[str, ...]
    changed_rules: tuple[str, ...]
    risks: tuple[str, ...]
    warnings: tuple[str, ...]
    nonce: str

    def __repr__(self):
        return f"ConfirmationView(policy_id={self.policy_id!r}, version={self.version})"


def _risks(rules):
    notes = []
    for rule in rules:
        if rule["kind"] == "parameter_limit" and rule["requires_human_approval"]:
            notes.append(f"{rule['rule_id']}: {rule['parameter']} 超過 {rule['max_value']} 時需要人工核准")
        if rule["effect"] != "allow":
            continue
        if rule["kind"] == "external_transfer":
            notes.append(
                f"{rule['rule_id']}: 允許把 {', '.join(rule['resource_ids'])} 經 "
                f"{', '.join(rule['channels'])} 傳給 {', '.join(rule['recipient_ids'])}"
            )
        if rule["kind"] == "data_access" and rule["access_mode"] == "raw_allowed":
            notes.append(f"{rule['rule_id']}: 允許讀取原始資料列")
        if rule["kind"] == "tool_execution" and rule["max_side_effect"] in {"write", "external"}:
            notes.append(f"{rule['rule_id']}: 工具可產生 {rule['max_side_effect']} 副作用")
        if rule["requires_human_approval"]:
            notes.append(f"{rule['rule_id']}: 執行時需要人工核准")
    return tuple(notes)


class ConfirmationService:
    def __init__(self, store):
        self._store = store
        self._pending: dict[str, tuple] = {}
        self._lock = RLock()

    def review(self, policy_id, version, *, viewer: PrincipalRef, warnings=()) -> ConfirmationView:
        if viewer.principal_type != "human":
            raise PermissionError("Only a human can review a policy for activation")
        row = self._store.get(policy_id, version)
        if row is None or row[0].state != "pending_confirmation":
            raise ValueError("Policy is not waiting for confirmation")
        doc, revision = row
        rules = [rule.model_dump(mode="json") for rule in doc.rules]
        active = self._store.active(doc.task_id)
        before = {rule.rule_id: rule.model_dump(mode="json") for rule in (active.rules if active else ())}
        after = {rule["rule_id"]: rule for rule in rules}
        nonce = secrets.token_urlsafe(24)
        with self._lock:
            self._pending[nonce] = (
                viewer, policy_id, version, revision, doc.draft_hash,
                (active.policy_id, active.version) if active else None,
            )
        return ConfirmationView(
            policy_id, version, doc.task_id, doc.draft_hash,
            json.dumps(rules, ensure_ascii=False, indent=2, sort_keys=True),
            tuple(sorted(after.keys() - before.keys())),
            tuple(sorted(before.keys() - after.keys())),
            tuple(sorted(key for key in after.keys() & before.keys() if after[key] != before[key])),
            _risks(rules), tuple(warnings), nonce,
        )

    def discard(self, nonce) -> None:
        """Invalidate a review, e.g. after a wrong hash was typed."""
        with self._lock:
            self._pending.pop(nonce, None)

    def confirm(self, nonce, *, confirmed_draft_hash, approver: PrincipalRef, authorized_task_id):
        with self._lock:
            pending = self._pending.pop(nonce, None)  # single use, even on failure
        if pending is None:
            raise PermissionError("Unknown or already used confirmation nonce")
        viewer, policy_id, version, revision, draft_hash, expected_active = pending
        if approver != viewer:
            raise PermissionError("The approver must be the human who reviewed the draft")
        if confirmed_draft_hash != draft_hash:
            raise PermissionError("Confirmed hash differs from the reviewed draft")
        policy, _ = self._store.activate(
            policy_id, version, expected_revision=revision, confirmed_hash=confirmed_draft_hash,
            approver=approver, authorized_task_id=authorized_task_id, expected_active=expected_active,
        )
        return policy
