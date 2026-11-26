from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import EXTRACTOR, OWNER, POLICY, TASK, activate, confirm, draft, sample_rules
from handofflock.core.policy_store import PolicyConflict, PolicyStore


def pending(store):
    doc, revision = draft(store)
    return store.submit(doc.policy_id, doc.version, expected_revision=revision)


def test_draft_and_pending_have_no_enforcement_effect(store):
    doc, revision = draft(store)
    assert doc.state == "draft"
    assert store.active(TASK) is None
    assert store.submit(POLICY, doc.version, expected_revision=revision)[0].state == "pending_confirmation"
    assert store.active(TASK) is None


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"approver": EXTRACTOR}, PermissionError),
        ({"authorized_task_id": "another_task"}, PermissionError),
        ({"confirmed_hash": "sha256:" + "0" * 64}, PolicyConflict),
        ({"expected_revision": 1}, PolicyConflict),
        ({"expected_active": (POLICY, 3)}, PolicyConflict),
    ],
)
def test_activation_requires_matching_confirmation(store, changes, error):
    doc, revision = pending(store)
    with pytest.raises(error):
        confirm(store, doc, revision, **changes)
    assert store.active(TASK) is None


def test_draft_edit_changes_hash_and_freezes_when_submitted(store):
    doc, rev = draft(store)
    rules = sample_rules()[1:]
    changed, changed_revision = store.edit_draft(POLICY, doc.version, expected_revision=rev, rules=rules)
    assert changed.draft_hash != doc.draft_hash
    with pytest.raises(PolicyConflict):
        store.submit(POLICY, doc.version, expected_revision=rev)
    store.submit(POLICY, doc.version, expected_revision=changed_revision)
    with pytest.raises(PolicyConflict):
        store.edit_draft(POLICY, doc.version, expected_revision=changed_revision + 1, rules=rules)


def test_activation_supersedes_previous_version_without_rewriting_rules(store):
    old, _ = activate(store)
    new, _ = activate(store, expected_active=(POLICY, old.version))
    superseded, _ = store.get(POLICY, old.version)
    assert superseded.state == "superseded"
    assert superseded.rules == old.rules
    assert superseded.policy_hash == old.policy_hash
    assert store.active(TASK) == new


def test_active_policy_cannot_be_edited_or_mutated_through_read_result(store):
    doc, rev = activate(store)
    with pytest.raises(PolicyConflict):
        store.edit_draft(POLICY, doc.version, expected_revision=rev, rules=sample_rules()[1:])
    doc.rules.clear()
    assert len(store.active(TASK).rules) == len(sample_rules())


def test_revoked_policy_stays_invalid(store):
    doc, rev = activate(store)
    revoked, _ = store.revoke(POLICY, doc.version, expected_revision=rev, approver=OWNER, authorized_task_id=TASK)
    assert revoked.state == "revoked"
    assert store.active(TASK) is None
    with pytest.raises(PolicyConflict):
        confirm(store, doc, rev)


def test_concurrent_activation_only_promotes_one_version(tmp_path):
    first = PolicyStore(tmp_path / "policy.sqlite")
    second = PolicyStore(tmp_path / "policy.sqlite")
    try:
        drafts = [pending(first), pending(second)]

        def attempt(entry):
            store, (doc, revision) = entry
            try:
                return confirm(store, doc, revision)[0].version
            except PolicyConflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            winners = list(pool.map(attempt, zip((first, second), drafts)))
        assert sum(version is not None for version in winners) == 1
        assert first.active(TASK).version in winners
    finally:
        first.close()
        second.close()
